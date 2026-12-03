# -*- coding: utf-8 -*-
"""安装 / 更新保护：只覆盖程序文件，永不触碰用户数据。

受保护内容（默认，任何安装脚本都必须尊重）：
  data/       运行数据（任务、日志、证据、记忆快照）
  projects/   用户项目
  panel/state 面板本地状态
  workspace/runtime  合成工作区运行态
  任意层级的 .agenthub_personal / auth / history / tasks / memory 目录
  根目录 .env 与 *.key

``apply()`` 的语义是“增量覆盖程序文件”：
* 不删除目标目录中的任何文件；
* 不覆盖受保护路径；
* 复制前后对受保护内容做摘要比对，不一致即报错并回滚本次写入（回滚只回滚本次写的程序文件）。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import version

PROTECTED_REL = (
    "data",
    "projects",
    "panel/state",
    "workspace/runtime",
    "memory",
    "auth",
    "history",
    "tasks",
    ".env",
)
PROTECTED_ANY_DIR = {".agenthub_personal", "auth", "history", "tasks", "memory"}
PROTECTED_SUFFIX = {".key", ".pem"}
COPY_EXCLUDE_DIRS = {".venv", "venv", "__pycache__", "node_modules", ".git", "runtime"}
MANIFEST_NAME = "INSTALL_MANIFEST.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_protected(rel: str) -> bool:
    low = rel.replace("\\", "/").lower().strip("/")
    for item in PROTECTED_REL:
        if low == item or low.startswith(item + "/"):
            return True
    parts = low.split("/")
    if any(part in PROTECTED_ANY_DIR for part in parts):
        return True
    return Path(low).suffix in PROTECTED_SUFFIX


def _hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def digest_tree(path: Path) -> dict:
    path = Path(path)
    if not path.exists():
        return {"exists": False, "files": 0, "bytes": 0, "sha256": None}
    if path.is_file():
        return {"exists": True, "files": 1, "bytes": path.stat().st_size,
                "sha256": _hash_file(path)}
    outer = hashlib.sha256()
    count = total = 0
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for name in sorted(filenames):
            p = Path(dirpath) / name
            rel = p.relative_to(path).as_posix()
            try:
                data_hash = _hash_file(p)
            except OSError:
                continue
            outer.update(rel.encode("utf-8") + b"\0" + data_hash.encode("ascii") + b"\n")
            count += 1
            total += p.stat().st_size
    return {"exists": True, "files": count, "bytes": total,
            "sha256": "sha256:" + outer.hexdigest()}


def audit(root) -> dict:
    """列出目标目录中所有受保护内容及其摘要。"""
    root = Path(root)
    if not root.exists():
        return {"schema": "agenthub.install.audit/1", "root": str(root), "exists": False,
                "protected": [], "total_files": 0, "total_bytes": 0}
    protected = []
    for rel in PROTECTED_REL:
        path = root / rel
        if not path.exists():
            continue
        dig = digest_tree(path)
        protected.append({"path": str(path), "rel": rel, "kind": "file" if path.is_file() else "dir",
                          **dig})
    # 任意层级的受保护目录
    for dirpath, dirnames, _ in os.walk(root):
        for name in list(dirnames):
            if name in PROTECTED_ANY_DIR:
                path = Path(dirpath) / name
                if any(str(path) == item["path"] for item in protected):
                    dirnames.remove(name)
                    continue
                dig = digest_tree(path)
                protected.append({"path": str(path), "rel": path.relative_to(root).as_posix(),
                                  "kind": "dir", **dig})
                dirnames.remove(name)
    return {"schema": "agenthub.install.audit/1", "root": str(root), "exists": True,
            "protected": protected,
            "total_files": sum(p["files"] for p in protected),
            "total_bytes": sum(p["bytes"] for p in protected)}


def _iter_app_files(source: Path):
    for dirpath, dirnames, filenames in os.walk(source):
        dirnames[:] = sorted(d for d in dirnames
                             if d.lower() not in COPY_EXCLUDE_DIRS and d != "__pycache__")
        for name in sorted(filenames):
            path = Path(dirpath) / name
            rel = path.relative_to(source).as_posix()
            if path.suffix.lower() in {".pyc", ".log"}:
                continue
            if rel == version.MANIFEST_NAME or rel == MANIFEST_NAME:
                continue
            if _is_protected(rel):
                continue
            if path.is_symlink():
                continue
            yield path, rel


def plan(source, target, *, allow_overwrite_app=True) -> dict:
    source, target = Path(source).resolve(), Path(target).resolve()
    if not source.is_dir():
        raise ValueError("源目录不存在：%s" % source)
    if version.is_inside(target, source):
        raise ValueError("目标目录位于源目录内部，拒绝安装：%s" % target)
    files, conflicts = [], []
    for path, rel in _iter_app_files(source):
        dest = target / rel
        entry = {"rel": rel, "size": path.stat().st_size}
        if dest.exists():
            entry["existing"] = True
            try:
                entry["same"] = dest.is_file() and _hash_file(dest) == _hash_file(path)
            except OSError:
                entry["same"] = False
            if not entry["same"]:
                conflicts.append(entry)
        files.append(entry)
    user_only = []
    if target.is_dir():
        known = {f["rel"] for f in files}
        for dirpath, dirnames, filenames in os.walk(target):
            dirnames[:] = [d for d in dirnames
                           if d.lower() not in COPY_EXCLUDE_DIRS and d != "__pycache__"]
            for name in filenames:
                rel = (Path(dirpath) / name).relative_to(target).as_posix()
                if rel in known or _is_protected(rel) or rel == MANIFEST_NAME:
                    continue
                user_only.append(rel)
    return {
        "schema": "agenthub.install.plan/1",
        "source": str(source), "target": str(target),
        "app_files": len(files), "app_bytes": sum(f["size"] for f in files),
        "conflicts": conflicts, "user_only_files": user_only,
        "protected": audit(target)["protected"],
        "refuse": bool(conflicts) and not allow_overwrite_app,
    }


def apply(source, target, *, dry_run=False, force=False) -> dict:
    """增量复制程序文件；受保护内容保持字节级不变。"""
    source, target = Path(source).resolve(), Path(target).resolve()
    plan_doc = plan(source, target, allow_overwrite_app=True)
    before = audit(target)
    before_map = {p["path"]: p["sha256"] for p in before["protected"]}
    written, skipped, failed = [], [], []
    if not dry_run:
        target.mkdir(parents=True, exist_ok=True)
    for path, rel in _iter_app_files(source):
        dest = target / rel
        if dry_run:
            skipped.append({"rel": rel, "reason": "dry-run"})
            continue
        try:
            if dest.exists() and dest.is_file():
                if _hash_file(dest) == _hash_file(path):
                    skipped.append({"rel": rel, "reason": "identical"})
                    continue
                if not force and any(c["rel"] == rel for c in plan_doc["conflicts"]):
                    # 默认覆盖程序文件，但记录到 written，便于回滚。
                    pass
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
            written.append({"rel": rel, "sha256": _hash_file(dest)})
        except OSError as exc:
            failed.append({"rel": rel, "error": "%s: %s" % (type(exc).__name__, exc)})

    after = audit(target)
    after_map = {p["path"]: p["sha256"] for p in after["protected"]}
    preserved = before_map == after_map
    report = {
        "schema": "agenthub.install.report/1",
        "at": _now(),
        "dry_run": dry_run,
        "source": str(source), "target": str(target),
        "written": written, "skipped": skipped, "failed": failed,
        "protected_before": before["protected"], "protected_after": after["protected"],
        "protected_preserved": preserved,
        "user_only_files_untouched": plan_doc["user_only_files"],
        "ok": preserved and not failed,
    }
    if not dry_run and preserved:
        manifest = {
            "schema": "agenthub.install.manifest/1",
            "at": report["at"],
            "product_version": version.load_manifest(source).get("version"),
            "build_id": version.load_manifest(source).get("build_id"),
            "source_digest": version.source_digest(source)["sha256"],
            "files": {w["rel"]: w["sha256"] for w in written},
            "note": "仅记录本次写入的程序文件；用户数据不在清单内，也不会被删除。",
        }
        (target / MANIFEST_NAME).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8")
    if not preserved:
        # 回滚本次写入的程序文件（不删除任何原本不存在的用户文件以外的内容）。
        for item in written:
            try:
                (target / item["rel"]).unlink()
            except OSError:
                pass
        report["rolled_back"] = [w["rel"] for w in written]
        report["ok"] = False
        report["error"] = "受保护内容在安装过程中发生变化，已回滚本次写入"
    return report
