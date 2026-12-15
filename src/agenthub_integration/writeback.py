# -*- coding: utf-8 -*-
"""Approved writeback/merge from verified N02 task outputs into S03 projects.

Never mutates an S03 project without:
1. An explicit dry-run plan (with per-file base hashes & unified diffs);
2. An active S03 write grant (``files_writable`` or ``task_workspace``) covering
   every target relative path and excluding all credential paths;
3. Local console confirmation (real TTY or test-mode triple guard);
4. Full backup of overwritten files before applying, enabling byte-for-byte
   rollback.
"""
from __future__ import annotations

import argparse
import difflib
import getpass
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import data_root, project_bridge

SCHEMA_PLAN = "agenthub.writeback.plan/1"
SCHEMA_APPLY = "agenthub.writeback.apply/1"
_COMPLETED_STATES = {"SUCCEEDED", "COMPLETED_REVIEW_REQUIRED", "ACCEPTED", "DONE"}


class WritebackError(RuntimeError):
    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message
        self.detail = detail or {}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _writeback_dir() -> Path:
    root = data_root.root() / "writeback"
    for sub in ("plans", "backups"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def _load_task_row(task_id: str) -> dict:
    db_path = data_root.root() / "n02" / "var" / "n02.db"
    if not db_path.is_file():
        raise WritebackError("LEDGER_MISSING", "N02 账本不存在: %s" % db_path)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise WritebackError("TASK_NOT_FOUND", "账本中不存在任务: %s" % task_id)
    return dict(row)


def _console_guard() -> str:
    app_dir = Path(__file__).resolve().parents[1] / "app"
    if not app_dir.is_dir():
        app_dir = Path(__file__).resolve().parents[2] / "app"
    if str(app_dir) not in sys.path:
        sys.path.insert(0, str(app_dir))
    from l05 import l05_approval
    kind = l05_approval._console_kind()
    if kind is None:
        raise WritebackError(
            "LOCAL_CONSOLE_REQUIRED",
            "回写必须在本机真实终端确认（拒绝非交互/未受控环境）",
        )
    return kind


def _resolve_candidate_dir(task_row: dict, source_dir: str | Path | None) -> Path:
    if source_dir:
        cand = Path(source_dir).resolve()
        if not cand.is_dir():
            raise WritebackError("SOURCE_DIR_MISSING", "回写源目录不存在: %s" % cand)
        return cand
    task_id = task_row["task_id"]
    outbox = data_root.root() / "n02" / "outbox" / "results" / task_id
    for candidate in (outbox / "workspace", outbox / "files", outbox):
        if candidate.is_dir():
            return candidate
    raise WritebackError("WRITEBACK_SOURCE_MISSING",
                         "任务 %s 没有可回写的输出目录: %s" % (task_id, outbox))


def _validate_task_id(task_id):
    if not re.fullmatch(r"N02-[A-Z0-9][A-Z0-9-]{3,40}", str(task_id)):
        raise WritebackError("TASK_ID_INVALID", "任务标识无效")


def _serialized(fn):
    from functools import wraps
    @wraps(fn)
    def wrapped(*args, **kwargs):
        from agenthub_projects.util import writer_lock
        with writer_lock():
            return fn(*args, **kwargs)
    return wrapped


@_serialized
def plan_writeback(task_id: str, *, files: list[str] | None = None,
                   source_dir: str | Path | None = None) -> dict:
    _validate_task_id(task_id)
    task_row = _load_task_row(task_id)
    state = str(task_row.get("state") or "").upper()
    if state not in _COMPLETED_STATES:
        raise WritebackError("TASK_NOT_COMPLETED",
                             "只有已完成任务才能生成回写计划（当前状态：%s）" % state)

    raw_pid = str(task_row.get("project_id") or "")
    s03_id = project_bridge.from_n02_id(raw_pid)
    project = project_bridge.find_project(s03_id)
    if not project:
        raise WritebackError("S03_PROJECT_UNKNOWN", "找不到对应的 S03 项目: %s" % raw_pid)
    target_root = Path(project["path"]).resolve()
    if not target_root.is_dir():
        raise WritebackError("TARGET_MISSING", "S03 目标目录不存在: %s" % target_root)

    cand_dir = _resolve_candidate_dir(task_row, source_dir)
    selected_rels: list[str] = []
    if files:
        selected_rels = [str(f).replace("\\", "/").lstrip("/") for f in files if str(f).strip()]
    else:
        for p in sorted(cand_dir.rglob("*")):
            if p.is_file():
                rel = p.relative_to(cand_dir).as_posix()
                if rel in ("RESULT.json", "MANIFEST.json", "project.json") or rel.startswith(".agenthub"):
                    continue
                selected_rels.append(rel)
    if not selected_rels:
        raise WritebackError("WRITEBACK_EMPTY", "没有可回写的文件")

    from agenthub_projects import grants
    access = grants.check_access(s03_id, need="write", rel_paths=selected_rels)
    if not access.get("allowed"):
        raise WritebackError(access.get("code", "S03_WRITE_DENIED"),
                             access.get("reason", "S03 写授权不足"), detail=access)

    entries: list[dict[str, Any]] = []
    for rel in selected_rels:
        src_file = (cand_dir / rel).resolve()
        if not src_file.is_file() or not src_file.is_relative_to(cand_dir):
            raise WritebackError("SOURCE_FILE_MISSING", "待回写文件不存在或越界: %s" % rel)
        dst_file = (target_root / rel).resolve()
        if not dst_file.is_relative_to(target_root):
            raise WritebackError("TARGET_PATH_ESCAPE", "目标路径越界: %s" % rel)
        new_bytes = src_file.read_bytes()
        new_sha = _sha256_bytes(new_bytes)
        existed = dst_file.is_file()
        base_bytes = dst_file.read_bytes() if existed else b""
        base_sha = _sha256_bytes(base_bytes) if existed else ""
        if existed and new_sha == base_sha:
            continue
        diff_lines = list(difflib.unified_diff(
            base_bytes.decode("utf-8", errors="replace").splitlines(keepends=True),
            new_bytes.decode("utf-8", errors="replace").splitlines(keepends=True),
            fromfile="a/" + rel, tofile="b/" + rel,
        ))
        entries.append({
            "rel": rel,
            "action": "modify" if existed else "create",
            "src_path": str(src_file),
            "new_sha256": new_sha,
            "base_sha256": base_sha,
            "bytes": len(new_bytes),
            "diff": "".join(diff_lines)[:8000],
        })

    if not entries:
        raise WritebackError("WRITEBACK_NO_CHANGES", "待回写文件与 S03 目标完全一致，无需合并")

    core = {
        "schema": SCHEMA_PLAN,
        "task_id": task_id,
        "s03_project_id": s03_id,
        "grant_id": access["grant_id"],
        "target_root": str(target_root),
        "source_dir": str(cand_dir),
        "files": [{k: v for k, v in e.items() if k != "diff"} for e in entries],
    }
    plan_sha256 = _sha256_bytes(json.dumps(core, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    plan_doc = {**core, "plan_sha256": plan_sha256, "diffs": entries, "created_at": _now()}
    plan_path = _writeback_dir() / "plans" / ("%s.json" % task_id)
    plan_path.write_text(json.dumps(plan_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "plan_path": str(plan_path), "plan": plan_doc}


@_serialized
def apply_writeback(task_id: str, *, confirm_sha256: str, actor: str = "") -> dict:
    _validate_task_id(task_id)
    console_kind = _console_guard()
    wb_dir = _writeback_dir()
    plan_path = wb_dir / "plans" / ("%s.json" % task_id)
    if not plan_path.is_file():
        raise WritebackError("PLAN_NOT_FOUND", "回写计划不存在: %s" % plan_path)
    plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    if str(confirm_sha256 or "").strip() != str(plan.get("plan_sha256") or ""):
        raise WritebackError("PLAN_DIGEST_MISMATCH", "确认摘要与回写计划不一致")

    core = {key: plan[key] for key in ("schema", "task_id", "s03_project_id", "grant_id", "target_root", "source_dir", "files")}
    actual = _sha256_bytes(json.dumps(core, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    if actual != plan["plan_sha256"] or plan["task_id"] != task_id:
        raise WritebackError("PLAN_DIGEST_MISMATCH", "计划内容摘要不符")
    s03_id = plan["s03_project_id"]
    project = project_bridge.find_project(s03_id)
    if not project or Path(project["path"]).resolve() != Path(plan["target_root"]).resolve():
        raise WritebackError("TARGET_PATH_ESCAPE", "计划目标与登记工程不符")
    rels = [f["rel"] for f in plan["files"]]
    from agenthub_projects import grants
    access = grants.check_access(s03_id, need="write", rel_paths=rels)
    if not access.get("allowed"):
        raise WritebackError(access.get("code", "S03_WRITE_DENIED"),
                             access.get("reason", "S03 写授权已失效"), detail=access)

    target_root = Path(plan["target_root"]).resolve()
    source_root = Path(plan["source_dir"]).resolve()
    # Read and bind all source bytes before changing any destination.
    source_bytes = {}
    for item in plan["files"]:
        src = Path(item["src_path"]).resolve()
        if not src.is_relative_to(source_root) or src != (source_root / item["rel"]).resolve():
            raise WritebackError("SOURCE_PATH_ESCAPE", "源文件路径越界")
        contents = src.read_bytes()
        if _sha256_bytes(contents) != item["new_sha256"]:
            raise WritebackError("SOURCE_DIGEST_MISMATCH", "源文件在规划后改变")
        source_bytes[item["rel"]] = contents
    # Conflict check before mutating anything
    for item in plan["files"]:
        dst = (target_root / item["rel"]).resolve()
        if not dst.is_relative_to(target_root):
            raise WritebackError("TARGET_PATH_ESCAPE", "目标路径越界: %s" % item["rel"])
        current_sha = _sha256_file(dst) if dst.is_file() else ""
        if current_sha != item["base_sha256"]:
            raise WritebackError(
                "WRITEBACK_CONFLICT",
                "目标文件在规划后发生变更，拒绝覆盖：%s" % item["rel"],
                detail={"rel": item["rel"], "expected": item["base_sha256"], "actual": current_sha},
            )

    apply_id = "wb-%s-%s" % (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"), uuid.uuid4().hex[:8])
    backup_dir = wb_dir / "backups" / apply_id
    backup_dir.mkdir(parents=True, exist_ok=True)

    applied: list[dict[str, Any]] = []
    for item in plan["files"]:
        rel = item["rel"]
        dst = (target_root / rel).resolve()
        backup_rel = ""
        if dst.is_file():
            bpath = backup_dir / rel
            bpath.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, bpath)
            backup_rel = rel
        applied.append({"rel": rel, "action": item["action"], "backup_rel": backup_rel,
                        "base_sha256": item["base_sha256"], "new_sha256": item["new_sha256"]})

    record = {
        "schema": SCHEMA_APPLY,
        "apply_id": apply_id,
        "task_id": task_id,
        "s03_project_id": s03_id,
        "grant_id": access["grant_id"],
        "plan_sha256": plan["plan_sha256"],
        "target_root": str(target_root),
        "backup_dir": str(backup_dir),
        "actor": actor or ("os:%s" % getpass.getuser()),
        "console_kind": console_kind,
        "applied": applied,
        "at": _now(),
    }
    from agenthub_projects.util import write_json
    record["state"] = "PREPARED"
    write_json(backup_dir / "manifest.json", record)
    changed = []
    try:
        for item in applied:
            dst = (target_root / item["rel"]).resolve()
            if not dst.is_relative_to(target_root):
                raise WritebackError("TARGET_PATH_ESCAPE", "目标路径越界")
            current = _sha256_file(dst) if dst.is_file() else ""
            if current != item["base_sha256"]:
                raise WritebackError("WRITEBACK_CONFLICT", "目标文件在回写前改变")
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + "." + uuid.uuid4().hex + ".wb.tmp")
            try:
                tmp.write_bytes(source_bytes[item["rel"]])
                os.replace(tmp, dst)
                changed.append(item)
            finally:
                tmp.unlink(missing_ok=True)
        record["state"] = "APPLIED"
        write_json(backup_dir / "manifest.json", record)
    except Exception as error:
        recovery_errors = []
        for item in reversed(changed):
            try:
                dst = (target_root / item["rel"]).resolve()
                if not dst.is_relative_to(target_root):
                    raise WritebackError("TARGET_PATH_ESCAPE", "恢复路径越界")
                if item["backup_rel"]:
                    shutil.copy2(backup_dir / item["backup_rel"], dst)
                else:
                    dst.unlink(missing_ok=True)
            except Exception as recovery_error:
                recovery_errors.append({"rel": item["rel"], "error": str(recovery_error)})
        record["state"] = "RECOVERY_REQUIRED" if recovery_errors else "ROLLED_BACK_AFTER_ERROR"
        record["recovery_errors"] = recovery_errors
        record["apply_error"] = str(error)
        write_json(backup_dir / "manifest.json", record)
        if recovery_errors:
            raise WritebackError("WRITEBACK_RECOVERY_REQUIRED", "部分文件恢复失败，需人工恢复",
                                 {"apply_id": apply_id, "errors": recovery_errors}) from error
        raise
    with (wb_dir / "audit.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"event": "apply", **record}, ensure_ascii=False) + "\n")
    try:
        project_bridge.sync_n02(s03_id)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, **record}


@_serialized
def rollback_writeback(apply_id: str) -> dict:
    if not re.fullmatch(r"wb-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}", str(apply_id)):
        raise WritebackError("APPLY_ID_INVALID", "回滚标识无效")
    _console_guard()
    wb_dir = _writeback_dir()
    backup_dir = wb_dir / "backups" / apply_id
    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.is_file():
        raise WritebackError("BACKUP_NOT_FOUND", "回滚备份不存在: %s" % apply_id)
    record = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    target_root = Path(record["target_root"]).resolve()
    project = project_bridge.find_project(record["s03_project_id"])
    if not project or Path(project["path"]).resolve() != target_root:
        raise WritebackError("TARGET_PATH_ESCAPE", "恢复目标与登记工程不符")
    from agenthub_projects import grants
    access = grants.check_access(record["s03_project_id"], need="write",
                                 rel_paths=[item["rel"] for item in record["applied"]])
    if not access.get("allowed"):
        raise WritebackError(access.get("code", "S03_WRITE_DENIED"), "恢复授权已失效")
    # Validate every backup and destination before changing the first byte.
    backups = {}
    for item in record["applied"]:
        dst = (target_root / item["rel"]).resolve()
        if not dst.is_relative_to(target_root):
            raise WritebackError("TARGET_PATH_ESCAPE", "恢复路径越界")
        if item.get("backup_rel"):
            bpath = (backup_dir / item["backup_rel"]).resolve()
            if not bpath.is_relative_to(backup_dir.resolve()):
                raise WritebackError("BACKUP_PATH_ESCAPE", "备份路径越界")
            contents = bpath.read_bytes()
            if not item.get("base_sha256") or _sha256_bytes(contents) != item["base_sha256"]:
                raise WritebackError("BACKUP_DIGEST_MISMATCH", "恢复备份摘要不符")
            backups[item["rel"]] = contents
        current = _sha256_file(dst) if dst.is_file() else ""
        if current != item["new_sha256"]:
            raise WritebackError("WRITEBACK_CONFLICT", "目标在回写后改变，拒绝恢复覆盖")
    restored = []
    removed = []
    for item in record["applied"]:
        rel = item["rel"]
        dst = (target_root / rel).resolve()
        if not dst.is_relative_to(target_root):
            raise WritebackError("TARGET_PATH_ESCAPE", "目标路径越界: %s" % rel)
        if item.get("backup_rel"):
            bpath = (backup_dir / item["backup_rel"]).resolve()
            if not bpath.is_relative_to(backup_dir.resolve()):
                raise WritebackError("BACKUP_PATH_ESCAPE", "备份路径越界")
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + "." + uuid.uuid4().hex + ".wb.tmp")
            try:
                tmp.write_bytes(backups[rel])
                os.replace(tmp, dst)
            finally:
                tmp.unlink(missing_ok=True)
            restored.append(rel)
        elif dst.is_file():
            dst.unlink()
            removed.append(rel)
    out = {"ok": True, "apply_id": apply_id, "restored": restored, "removed": removed, "at": _now()}
    with (wb_dir / "audit.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"event": "rollback", **out}, ensure_ascii=False) + "\n")
    try:
        project_bridge.sync_n02(record["s03_project_id"])
    except Exception:  # noqa: BLE001
        pass
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="AgentHub approved writeback CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_plan = sub.add_parser("plan")
    p_plan.add_argument("--task-id", required=True)
    p_plan.add_argument("--source-dir", default=None)
    p_plan.add_argument("--files", nargs="*", default=None)
    p_apply = sub.add_parser("apply")
    p_apply.add_argument("--task-id", required=True)
    p_apply.add_argument("--confirm-sha256", required=True)
    p_apply.add_argument("--actor", default="")
    p_rb = sub.add_parser("rollback")
    p_rb.add_argument("--apply-id", required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "plan":
            res = plan_writeback(args.task_id, files=args.files, source_dir=args.source_dir)
        elif args.cmd == "apply":
            res = apply_writeback(args.task_id, confirm_sha256=args.confirm_sha256, actor=args.actor)
        else:
            res = rollback_writeback(args.apply_id)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    except WritebackError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "error": exc.message, "detail": exc.detail},
                         ensure_ascii=False, indent=2), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
