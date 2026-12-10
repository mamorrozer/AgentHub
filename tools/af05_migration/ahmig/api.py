# -*- coding: utf-8 -*-
"""AF04-facing entry point: one function, one typed envelope.

``upgrade(request)`` is the *only* integration surface other work items need.
It never raises for a business refusal; it returns ``ok=false`` with a stable
code, so the caller can branch on data instead of on exceptions.
"""
from __future__ import annotations

import os
import platform
import sys
import time
from pathlib import Path

from . import (authorize, backup, detect, fsutil, journal as journal_mod,
               matrix, migrate, plan as plan_mod, preflight, verify, versions)
from .errors import Refusal

SCHEMA = "agenthub.af05.result/1"
LOCK_REL = ".ahmig/MIGRATION.lock"


def _envelope(**fields) -> dict:
    base = {"schema": SCHEMA, "ok": False, "code": None, "stage": None,
            "generated_at": fsutil.now_iso(),
            "environment": {"python": sys.version.split()[0], "platform": platform.platform()}}
    base.update(fields)
    return base


_LOCK_HANDLES = {}


def _lock(root: Path, *, pid_note: str = "") -> dict:
    import threading
    key = (str(root.resolve()), threading.get_ident())
    if key in _LOCK_HANDLES:
        _LOCK_HANDLES[key][1] += 1
        return {"state": "HELD", "pid": os.getpid()}
    path = root / LOCK_REL
    gate = path.with_suffix(".gate")
    gate.parent.mkdir(parents=True, exist_ok=True)
    handle = gate.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise Refusal("E_LOCK_HELD", "迁移锁被其他执行器持有", {}) from exc
    _LOCK_HANDLES[key] = [handle, 1]
    doc = {"state": "HELD", "pid": os.getpid(), "at": fsutil.now_iso(),
           "host": platform.node(), "note": pid_note}
    try:
        fsutil.atomic_write_json(path, doc)
    except BaseException:
        _LOCK_HANDLES.pop(key, None)
        handle.close()
        raise
    return doc


def _unlock(root: Path) -> None:
    import threading
    key = (str(root.resolve()), threading.get_ident())
    held = _LOCK_HANDLES.get(key)
    if not held:
        return
    held[1] -= 1
    if held[1]:
        return
    try:
        path = root / LOCK_REL
        doc = fsutil.read_json(path) or {}
        doc["state"] = "RELEASED"
        doc["released_at"] = fsutil.now_iso()
        fsutil.atomic_write_json(path, doc)
    finally:
        held[0].close()
        _LOCK_HANDLES.pop(key, None)


def _migration_id(root: Path, target: str) -> str:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    return "af05-%s-%s" % (stamp, fsutil.sha256_text(fsutil.norm_key(root))[:8])


def upgrade(request: dict) -> dict:
    started = time.time()
    mode = str(request.get("mode") or "apply").lower()
    target = str(request.get("target") or versions.TARGET)
    root_in = request.get("data_root")
    app_root = request.get("app_root")
    snapshot_dir = request.get("snapshot_dir")
    try:
        if mode == "inspect":
            return _inspect(root_in, app_root, started)
        if mode == "preflight":
            report = preflight.run(root_in, target=target, app_root=app_root,
                                   assume_stopped=bool(request.get("assume_stopped")),
                                   snapshot_dir=snapshot_dir)
            return _envelope(ok=True, mode=mode, root=report["root"], target=target,
                             detected=report["detected"], preflight=report,
                             plan=plan_mod.build(report, snapshot_dir=snapshot_dir),
                             elapsed_ms=int((time.time() - started) * 1000))
        root = preflight.resolve_root(root_in, app_root)
        if mode == "apply":
            return _apply(request, root, app_root, target, snapshot_dir, started)
        if mode == "resume":
            return _apply({**request, "resume": True}, root, app_root, target, snapshot_dir, started)
        if mode == "verify":
            return _verify_only(root, target, started)
        if mode == "rollback":
            return _rollback(request, root, target, started)
        if mode == "refresh":
            return _refresh_only(request, root, app_root, target, started)
        raise Refusal("E_UNCLASSIFIED", "未知 mode", {"mode": mode})
    except Refusal as exc:
        payload = exc.payload()
        return _envelope(ok=False, mode=mode, code=payload["code"], stage=payload["stage"],
                         error=payload["error"], detail=payload["detail"],
                         recoverable=payload["recoverable"],
                         elapsed_ms=int((time.time() - started) * 1000),
                         next_step=_next_step(payload["code"]))
    except Exception as exc:  # noqa: BLE001
        return _envelope(ok=False, mode=mode, code="E_UNCLASSIFIED", stage="unexpected",
                         error=str(exc), detail={"traceback": _short_trace()},
                         elapsed_ms=int((time.time() - started) * 1000))


def _short_trace() -> str:
    import traceback
    return "".join(traceback.format_exc())[-4000:]


def _next_step(code: str) -> str:
    table = {
        "E_DISK_SPACE_INSUFFICIENT": "清理空间或改用更大的卷后重跑 preflight",
        "E_BACKUP_TAMPERED": "不要覆盖现场；用未受篡改的快照重试，或从外部备份恢复",
        "E_DOWNGRADE_BLOCKED": "降级不在授权内；如需回退请恢复快照而不是降级运行新版本",
        "E_AE04_MODULE_MISSING": "提供含 AE04 的目标安装树（--app-root），不要自造执行历史",
        "E_ROOT_DECLARATION_MISMATCH": "修正 AGENTHUB_DATA_DIR / config/data_root.json 后重试",
        "E_LOCK_HELD": "确认没有另一个迁移进程；必要时人工检查 .ahmig/MIGRATION.lock",
        "E_JOURNAL_IN_PROGRESS": "用 mode=resume 续跑，或 mode=rollback 回到快照",
        "E_VERIFY_FAILED": "校验未通过；保留原数据并按 verify.details 恢复有效快照，不要手工编辑纪元文件",
    }
    return table.get(code, "按 OPERATOR_PLAN.md 对应条目处理")


def _inspect(root_in, app_root, started) -> dict:
    root = preflight.resolve_root(root_in, app_root)
    inv = detect.inventory(root)
    return _envelope(ok=True, mode="inspect", root=str(root),
                     version=inv["version"], units=detect.unit_status(inv),
                     totals=inv["totals"], tree=inv["tree"],
                     readonly_proof=inv["readonly_proof"],
                     elapsed_ms=int((time.time() - started) * 1000))


def _apply(request: dict, root: Path, app_root, target: str,
           snapshot_dir, started: float) -> dict:
    report = preflight.run(root, target=target, app_root=app_root,
                           assume_stopped=bool(request.get("assume_stopped")),
                           snapshot_dir=snapshot_dir)
    jr = journal_mod.Journal(root)
    auth_epoch_missing = not (root / ".ahmig" / "authorization_epoch.json").is_file()
    if jr.completed() and not auth_epoch_missing and not report.get("product_upgrade_required"):
        verification = _verify_only(root, target, started)
        if not verification.get("ok"):
            raise Refusal("E_VERIFY_FAILED", "已完成迁移但当前校验失败；拒绝返回 ALREADY_CURRENT",
                           {"verification": verification}, stage="verify")
        after = detect.inventory(root)
        return _envelope(ok=True, mode="apply", status="ALREADY_CURRENT",
                         root=str(root), target=target, snapshot=jr.snapshot(),
                         units=jr.unit_results(), tree=after["tree"], verify=verification,
                         elapsed_ms=int((time.time() - started) * 1000),
                         note="已存在完成且校验通过的迁移；未写任何字节")
    # A root stamped with the current product version by first-run still needs
    # AF05's authorization epoch. Without a marker or prior journal, initialize
    # it through the normal snapshot and verification path.
    if report.get("already_target") and not report.get("product_upgrade_required") and not jr.begin() and not auth_epoch_missing:
        after = detect.inventory(root)
        return _envelope(ok=True, mode="apply", status="ALREADY_CURRENT",
                         root=str(root), target=target, from_version=report["detected"],
                         units=[], tree=after["tree"],
                         elapsed_ms=int((time.time() - started) * 1000),
                         note="数据根已是目标版本；未写任何字节（AD06 允许表刷新请用 mode=refresh）")
    # A run closed by ROLLBACK_DONE is finished, not interrupted: a fresh apply
    # after a rollback must be able to start a new run.
    incomplete = jr.begin() is not None and jr._terminal() is None
    if incomplete and not request.get("resume"):
        return _envelope(ok=False, mode="apply", code="E_JOURNAL_IN_PROGRESS", stage="resume",
                         error="存在未完成的迁移", detail={"last_stage": jr.last_stage()},
                         recoverable=True, next_step=_next_step("E_JOURNAL_IN_PROGRESS"))
    _lock(root, pid_note="apply")
    try:
        ctx = migrate.Context(root, app_root, jr, Path(snapshot_dir or root / ".ahmig" / "snapshots"),
                              target, options={"migration_id": _migration_id(root, target),
                                               "target_build": request.get("target_build"),
                                               "product_upgrade_required": report.get("product_upgrade_required"),
                                               "product_identity": report.get("product_identity")})
        before_inv = report["inventory"]
        # Open the run *before* reading snapshot/unit state, so every query below
        # is scoped to this run and a previous COMPLETE/ROLLBACK cannot leak in.
        jr.append("RUN_BEGIN", detail={"root": str(root), "target": target,
                                       "from": report["detected"],
                                       "migration_id": ctx.options["migration_id"],
                                       "baseline": verify.baseline(before_inv)})
        jr.append("PREFLIGHT_OK", detail={"checks": report["checks"],
                                          "space": report["space"]})
        snap_doc = jr.snapshot()
        if snap_doc is None:
            base_dir = Path(snapshot_dir) if snapshot_dir else (root / ".ahmig" / "snapshots")
            snap_doc = backup.find_reusable(root, before_inv["tree"]["digest"], base_dir)
            if snap_doc is not None:
                jr.append("SNAPSHOT_REUSED", detail=snap_doc)
                journal_mod.crash_point("after_snapshot")
            else:
                snap = backup.create(root, base_dir, note="AF05 pre-migration",
                                 method=str(request.get("snapshot_method") or "auto"),
                                     snapshot_name=request.get("snapshot_name"))
                snap_doc = {"snapshot_dir": snap["snapshot_dir"],
                            "manifest_path": snap["manifest_path"],
                            "manifest_sha256": snap["manifest_sha256"],
                            "tree_digest": snap["manifest"]["tree_digest"],
                            "file_count": snap["manifest"]["file_count"],
                            "total_bytes": snap["manifest"]["total_bytes"],
                            "method": snap["manifest"]["method"]}
                jr.append("SNAPSHOT_VERIFIED", detail=snap_doc)
                journal_mod.crash_point("after_snapshot")
        else:
            verdict = backup.verify_or_refuse(
                snap_doc["snapshot_dir"],
                expected_manifest_sha256=snap_doc.get("manifest_sha256"),
                expected_tree_digest=snap_doc.get("tree_digest"))
            jr.append("RESUME", detail={"last_stage": jr.last_stage(),
                                        "snapshot_verify": verdict})
        journal_mod.crash_point("before_units")
        units = migrate.run(ctx, before_inv)
        journal_mod.crash_point("before_verify")
        after_inv = detect.inventory(root)
        vr = verify.run(before_inv, after_inv, target=target)
        gate = authorize.gate_report(root, after_inv)
        fsutil.atomic_write_json(root / ".ahmig" / "reports" / "VERIFY_REPORT.json", vr)
        fsutil.atomic_write_json(root / ".ahmig" / "reports" / "AUTHORIZATION_GATE.json", gate)
        fsutil.atomic_write_json(root / ".ahmig" / "reports" / "PLAN.json",
                                 plan_mod.build(report, snapshot_dir=snapshot_dir))
        jr.append("VERIFY", detail={"ok": vr["ok"], "failures": vr["failures"],
                                    "tree_after": after_inv["tree"]["digest"]})
        run_report = {
            "schema": "agenthub.af05.run/1",
            "migration_id": ctx.options["migration_id"],
            "root": str(root),
            "from": report["detected"],
            "to": target,
            "data_state": before_inv.get("data_state"),
            "snapshot": snap_doc,
            "units": units["units"],
            "verify": vr,
            "authorization_gate": {"checked": gate["checked"], "denied": gate["denied"],
                                   "codes": gate["denied_codes"]},
            "warnings": ctx.warnings,
            "tree_before": before_inv["tree"],
            "tree_after": after_inv["tree"],
        }
        fsutil.atomic_write_json(root / ".ahmig" / "reports" / "AF05_RUN.json", run_report)
        if not vr["ok"]:
            jr.append("VERIFY_FAILED", detail={"failures": vr["failures"]})
            if str(request.get("on_failure") or "stop") == "rollback":
                return _rollback({"data_root": str(root), "snapshot_dir": snap_doc["snapshot_dir"]},
                                 root, target, started, reason="verify_failed")
            return _envelope(ok=False, mode="apply", status="VERIFY_FAILED",
                             code="E_VERIFY_FAILED", stage="verify",
                             error="迁移后不变量校验失败", detail=vr,
                             snapshot=snap_doc, tree=after_inv["tree"],
                             next_step="mode=rollback 回到快照，并提交缺陷")
        jr.append("COMPLETE", detail={"verify_digest": fsutil.digest_json(vr["checks"]),
                                      "tree": after_inv["tree"]["digest"]})
        journal_mod.crash_point("before_complete")
        return _envelope(ok=True, mode="apply",
                         status=("INITIALIZED" if before_inv.get("data_state") == "EMPTY_INITIALIZED"
                                 and not incomplete else ("RESUMED" if incomplete else "MIGRATED")),
                         root=str(root), target=target, from_version=report["detected"],
                         data_state=before_inv.get("data_state"),
                         snapshot=snap_doc, units=units["units"], verify=vr,
                         authorization_gate={"checked": gate["checked"],
                                             "denied": gate["denied"],
                                             "codes": gate["denied_codes"]},
                         tree_before=before_inv["tree"], tree_after=after_inv["tree"],
                         elapsed_ms=int((time.time() - started) * 1000))
    finally:
        _unlock(root)


def _verify_only(root: Path, target: str, started: float) -> dict:
    jr = journal_mod.Journal(root)
    if not jr.completed():
        raise Refusal("E_JOURNAL_IN_PROGRESS", "没有已完成的迁移可验证",
                      {"last_stage": jr.last_stage()}, stage="verify")
    before = journal_mod.Journal(root).snapshot() or {}
    inv = detect.inventory(root)
    preflight.check_version(inv, target, [])
    vr = verify.run(_baseline_from_journal(root, jr), inv, target=target)
    gate = authorize.gate_report(root, inv)
    return _envelope(ok=vr["ok"], mode="verify", root=str(root), target=target,
                     verify=vr, authorization_gate={"checked": gate["checked"],
                                                    "denied": gate["denied"],
                                                    "codes": gate["denied_codes"]},
                     snapshot=before, elapsed_ms=int((time.time() - started) * 1000))


def _refresh_only(request: dict, root: Path, app_root, target: str, started: float) -> dict:
    """AD06 entry point: re-sync the project allowlist after a historical import.

    This is the *only* write path outside apply/rollback, and it is restricted
    to roots already migrated to the target build - it must never become a
    backdoor that skips preflight on an old root.
    """
    report = preflight.run(root, target=target, app_root=app_root,
                           assume_stopped=bool(request.get("assume_stopped")))
    inv = report["inventory"]
    detected = inv["version"]["detected_version"]
    if detected != target:
        raise Refusal("E_VERSION_UNSUPPORTED",
                      "refresh 只允许在已升级到目标版本的数据根上执行",
                      {"detected": detected, "target": target}, stage="preflight")
    jr = journal_mod.Journal(root)
    if jr.begin() is not None and jr._terminal() is None:
        raise Refusal("E_JOURNAL_IN_PROGRESS", "存在未完成的迁移，先 resume 再 refresh",
                      {"last_stage": jr.last_stage()}, stage="refresh")
    _lock(root, pid_note="refresh")
    try:
        ctx = migrate.Context(root, app_root, jr,
                              Path(request.get("snapshot_dir") or root / ".ahmig" / "snapshots"),
                              target, options={"migration_id": _migration_id(root, target)})
        result = migrate.refresh_allowlist(ctx, inv)
        jr.append("REFRESH", detail={"result": result,
                                     "config": fsutil.rel_posix(root, root / "config" / "n02.json")})
        after = detect.inventory(root)
        return _envelope(ok=True, mode="refresh",
                         status="REFRESHED" if result.get("added") else "ALREADY_CURRENT",
                         root=str(root), target=target, refresh=result,
                         tree=after["tree"], elapsed_ms=int((time.time() - started) * 1000))
    finally:
        _unlock(root)


def _baseline_from_journal(root: Path, jr) -> dict:
    """Rebuild the 'before' inventory shape needed by verify from the journal."""
    snap = jr.snapshot() or {}
    begin = jr.begin() or {}
    baseline = (begin.get("detail") or {}).get("baseline")
    if baseline:
        return baseline
    # Minimal shape: compare against the recorded pre-migration tree only.
    return {
        "root": str(root),
        "tree": {"digest": snap.get("tree_digest"), "files": snap.get("file_count"),
                 "bytes": snap.get("total_bytes")},
        "registry": {"entries": []},
        "n02": {"task_ledger": {}},
        "engine": {},
        "quota": {"files": []},
        "project_states": {"files": []},
        "config_n02": {"project_keys": []},
        "version": {"epoch": None},
        "selector": {},
    }


def _rollback(request: dict, root: Path, target: str, started: float, *,
              reason: str = "operator") -> dict:
    jr = journal_mod.Journal(root)
    if jr.rolled_back():
        return _envelope(ok=True, mode="rollback", status="ALREADY_ROLLED_BACK",
                         root=str(root),
                         elapsed_ms=int((time.time() - started) * 1000))
    snap_doc = jr.snapshot()
    snapshot_dir = request.get("snapshot_dir") or (snap_doc or {}).get("snapshot_dir")
    if not snapshot_dir:
        raise Refusal("E_ROLLBACK_REFUSED", "没有可用的迁移快照",
                      {"journal": str(jr.path)}, stage="rollback")
    expected_sha = request.get("expected_snapshot_sha256") or (snap_doc or {}).get("manifest_sha256")
    expected_tree = request.get("expected_tree_digest") or (snap_doc or {}).get("tree_digest")
    _lock(root, pid_note="rollback")
    try:
        jr.append("ROLLBACK_BEGIN", detail={"snapshot_dir": str(snapshot_dir),
                                            "reason": reason})
        created = jr.created_files()
        result = backup.restore(snapshot_dir, root, created=created, reset_epoch=True,
                                expected_manifest_sha256=expected_sha, expected_tree_digest=expected_tree)
        inv = detect.inventory(root)
        jr.append("ROLLBACK_DONE", detail={"ok": result["ok"],
                                           "tree": result["tree_digest_after"],
                                           "matches_snapshot": result["tree_matches_snapshot"],
                                           "byte_identical": result["byte_level"]["byte_identical"],
                                           "authorization_epoch": "ABSENT",
                                           "restored": result["restored_count"]})
        return _envelope(ok=bool(result["ok"]), mode="rollback", status="ROLLED_BACK",
                         root=str(root),
                         snapshot={"dir": str(snapshot_dir), "manifest_sha256": expected_sha},
                         rollback=result, byte_level=result["byte_level"],
                         authorization_epoch="ABSENT",
                         version_after=inv["version"],
                         tree=inv["tree"],
                         elapsed_ms=int((time.time() - started) * 1000))
    finally:
        _unlock(root)


def report_documents(root: str | Path) -> dict:
    root = Path(root)
    return {
        "verify": fsutil.read_json(root / ".ahmig" / "reports" / "VERIFY_REPORT.json"),
        "gate": fsutil.read_json(root / ".ahmig" / "reports" / "AUTHORIZATION_GATE.json"),
        "run": fsutil.read_json(root / ".ahmig" / "reports" / "AF05_RUN.json"),
        "health": fsutil.read_json(root / ".ahmig" / "reports" / "ARTIFACT_HEALTH.json"),
        "epoch": fsutil.read_json(root / ".ahmig" / "data_epoch.json"),
        "auth_epoch": fsutil.read_json(root / ".ahmig" / "authorization_epoch.json"),
        "journal": str(root / journal_mod.JOURNAL_REL),
        "matrix": matrix.build(),
    }
