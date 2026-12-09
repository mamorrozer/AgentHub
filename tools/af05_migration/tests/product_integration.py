# -*- coding: utf-8 -*-
"""AF05-R2 product integration tests.

These tests do **not** stub the product.  Every case builds a synthetic data root
(named ``AF05-R2`` synthetic), runs the real migration toolkit against it and then
drives the real N02 modules from a patched product tree:

    src.n02.approval    -> preview / approve / check_executable / check_repair
    src.n02.controller  -> execute / authorize
    src.n02.store       -> begin_execution (the atomic APPROVED->RUNNING gate)

Nothing touches a real data root, a real credential or the network.  A socket
guard records every ``connect`` attempt and the case fails if it is not zero.

Run:
    python product_integration.py --product <patched tree> --work <temp dir>
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent                     # .../tools/af05_migration
PATCH = TOOL.parent                    # .../MINIMAL_PATCH

EPOCH_CODES = {
    "AUTHORIZATION_EPOCH_MISSING",
    "AUTHORIZATION_EPOCH_CORRUPT",
    "AUTHORIZATION_EPOCH_TAMPERED",
    "AUTHORIZATION_EPOCH_UNVERIFIED",
    "AUTHORIZATION_EPOCH_ROLLED_BACK",
    "AUTHORIZATION_EPOCH_STALE",
    "LEGACY_APPROVAL_NOT_EXECUTABLE",
}

CASES = [
    "empty_root",
    "legacy_denied",
    "reapprove_allowed",
    "epoch_missing",
    "epoch_corrupt",
    "epoch_tampered",
    "epoch_rolled_back",
    "active_wal",
    "pre_n041_single_writer",
    "repeat_migration",
]

_NET = {"connects": 0}


def _install_socket_guard() -> None:
    real = socket.socket.connect
    real_ex = socket.socket.connect_ex

    def connect(self, address):  # pragma: no cover - must never be reached
        _NET["connects"] += 1
        raise RuntimeError("AF05-R2 test forbids network access: %r" % (address,))

    def connect_ex(self, address):  # pragma: no cover
        _NET["connects"] += 1
        raise RuntimeError("AF05-R2 test forbids network access: %r" % (address,))

    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    socket._af05_real_connect = real  # type: ignore[attr-defined]
    socket._af05_real_connect_ex = real_ex  # type: ignore[attr-defined]


# --------------------------------------------------------------------- fixture
PROJECT_ID = "prj-acme-0001"
LEGACY_TASK = "N02-LEGACY0001"
NEW_TASK = "N02-REAPPROVE1"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _json(path: Path, payload) -> None:
    _write(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def config_doc(root: Path, product: Path, python: Path, ledger_rel: str) -> dict:
    return {
        "schema": "agenthub.n02.config/1",
        "controller_tree": str(product),
        "python": str(python),
        "submitter_id": "af05-r2-test",
        "inbox_dir": "inbox/drafts",
        "reject_dir": "inbox/rejected",
        "outbox_dir": "outbox/results",
        "logs_dir": "var/logs",
        "ledger_db": ledger_rel,
        "projects": {PROJECT_ID: {"root": "projects/acme"}},
        "approval": {"default_expiry_seconds": 7200, "max_expiry_seconds": 86400},
        "execution": {"timeout_grace_seconds": 30},
    }


def build_root(root: Path, product: Path, python: Path, *, with_ledger: bool = True,
               pre_n041: bool = False) -> Path:
    """A synthetic v0.4.1 data root: registry, project, one legacy approval."""
    root.mkdir(parents=True, exist_ok=True)
    _json(root / "data_root.meta.json", {
        "schema": "agenthub.data-root/1", "product": "AgentHub",
        "data_root_id": "root-af05-r2-synthetic", "version": "0.4.1-preview",
        "build_id": "v041-20260801-PREVIEW-R2", "owner": "af05-r2-synthetic",
        "created_at": "2026-08-01T00:00:00+08:00",
        "notes": "AF05-R2 合成数据根；不含任何真实用户数据",
    })
    _json(root / "panel" / "state" / "projects.json", {
        "schema": "agenthub.panel.projects/1",
        "projects": [{
            "path": "projects/acme", "display_name": "acme", "short_name": "acme",
            "state_root": str(root / "projects" / "acme"),
            "workspace_root": str(root / "projects" / "acme"),
            "kind": "managed", "origin": "s03_import", "registered": True,
            "project_id": PROJECT_ID,
            "authorization": {"kind": "user_explicit", "note": None,
                              "at": "2026-08-01T00:00:00+08:00"},
            "created_at": "2026-08-01T00:00:00+08:00",
            "updated_at": "2026-08-01T00:00:00+08:00",
        }],
        "current": PROJECT_ID, "updated_at": "2026-08-01T00:00:00+08:00",
    })
    _json(root / "projects" / "acme" / "project.json", {
        "schema": "agenthub.n02.project/1", "project_id": PROJECT_ID,
        "content_root": "files", "name": "acme"})
    _write(root / "projects" / "acme" / "files" / "req.md", "# synthetic request\n\nfix it\n")
    _write(root / "config" / "n02.json", "")  # placeholder, replaced by caller
    _json(root / "runtime" / "ACTIVE_BASELINE.json", {
        "schema": "agenthub.runtime.baseline/1", "data_root": str(root),
        "version": "0.4.1-preview"})
    if with_ledger:
        db = root / "n02" / "var" / "n02.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        sys.path.insert(0, str(product))
        from src.n02 import store as store_mod  # noqa: E402
        import sqlite3
        conn = sqlite3.connect(str(db))
        ddl = store_mod.DDL
        conn.executescript(ddl)
        conn.execute(
            """INSERT INTO tasks (task_id, idempotency_key, content_sha256, file_sha256,
                   draft_path, project_id, project_identity, draft_schema, mode, template,
                   engineering_id, input_digest, policy_digest, task_key, workflow, handoff,
                   goal, constraints, allowed_files, expected_artifacts,
                   required_capabilities, preferred_worker, budget, expires_at, state,
                   received_at, updated_at, submitted_by, approved_at, approved_by,
                   approval_digest, approval_expires_at, approval_console, authorization,
                   reservation_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (LEGACY_TASK, "legacy-idem-0001", "sha256:legacy-content", "sha256:legacy-file",
             str(root / "inbox" / "drafts" / "legacy.json"), PROJECT_ID,
             "sha256:project-identity", "agenthub.n02.task-draft/1", "L0",
             "L0_deterministic", "", "sha256:input", "sha256:policy", "task_legacy",
             None, None, "legacy task approved before the migration",
             json.dumps(["synthetic"]),
             json.dumps([{"path": "req.md", "sha256": "0" * 64}]),
             json.dumps(["result.json"]), json.dumps(["text"]), "local",
             json.dumps({"max_runtime_seconds": 60, "max_launches": 0}),
             "2027-06-01T00:00:00Z", "APPROVED",
             "2026-11-01T09:00:00Z", "2026-11-01T10:00:00Z", "af05-r2-legacy",
             "2026-11-01T10:00:00Z", "legacy@host", "sha256:legacy-approval-digest",
             "2027-01-01T00:00:00Z", "legacy console", "explicit", None))
        if pre_n041:
            # Same product schema, minus the columns TaskStore._migrate owns:
            # a v0.4.1 ledger that predates the N04.1 bridge.
            for name in store_mod.N041_COLUMNS:
                conn.execute("ALTER TABLE tasks DROP COLUMN %s" % name)
        conn.commit()
        conn.close()
    return root


def prepare(root: Path, product: Path, python: Path, *, with_ledger: bool = True,
            pre_n041: bool = False) -> tuple:
    build_root(root, product, python, with_ledger=with_ledger, pre_n041=pre_n041)
    cfg_path = root.parent / (root.name + ".n02.json")
    ledger_rel = "n02/var/n02.db"
    _json(cfg_path, config_doc(root, product, python, ledger_rel))
    # Synthetic migration fixtures exercise the managed-root production gate.
    # They must never ask the TTY test harness to adopt a migrated epoch.
    os.environ.pop("AGENTHUB_DATA_ROOT_MODE", None)
    os.environ.pop("AGENTHUB_TEST_DATA_ROOT", None)
    os.environ["AGENTHUB_DATA_DIR"] = str(root.resolve())
    os.environ["AGENTHUB_N02_CONFIG"] = str(cfg_path)
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    for entry in (str(product), str(TOOL)):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    return root, cfg_path


def _upgrade(root, product, **kw):
    from ahmig import upgrade
    payload = {"mode": "apply", "data_root": str(root), "app_root": str(product)}
    payload.update(kw)
    return upgrade(payload)


def _legacy_state(db: Path) -> dict:
    import sqlite3
    conn = sqlite3.connect(str(db))
    try:
        row = conn.execute(
            "SELECT state, execution_started_at, execution_finished_at, approval_digest, "
            "controller_status, result_status FROM tasks WHERE task_id=?", (LEGACY_TASK,)).fetchone()
        starts = conn.execute(
            "SELECT COUNT(*) FROM events WHERE action='execute_start'").fetchone()[0]
    finally:
        conn.close()
    return {"state": row[0], "started": row[1], "finished": row[2], "digest": row[3],
            "controller_status": row[4], "result_status": row[5],
            "launches": starts, "execute_start_events": starts}


def _submit_new(cfg, store_mod, protocol, task_id=NEW_TASK) -> str:
    from datetime import datetime, timedelta, timezone
    project_root = cfg.project_root(PROJECT_ID)
    project = protocol.project_marker(project_root)
    raw = {
        "task_id": task_id,
        "project_id": PROJECT_ID,
        "goal": "post-epoch synthetic task",
        "constraints": ["synthetic only"],
        "allowed_files": ["req.md"],
        "expected_artifacts": ["result.json"],
        "required_capabilities": ["text"],
        "preferred_worker": "local",
        "budget": {"max_runtime_seconds": 60, "max_model_launches": 0},
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(
            timespec="seconds").replace("+00:00", "Z"),
        "idempotency_key": "af05-r2-" + task_id.lower(),
    }
    data = json.dumps(raw, ensure_ascii=False, sort_keys=True).encode("utf-8")
    path = cfg.inbox / (task_id.lower() + ".json")
    path.write_bytes(data)
    payload = protocol.normalize_draft(raw, project_root=project_root, project=project,
                                       moment=None)
    store_mod.receive(payload, draft_path=str(path),
                      file_sha256=protocol.sha256_bytes(data),
                      submitted_by="af05-r2-test", actor="af05-r2-test")
    return task_id


# ------------------------------------------------------------------------ cases
def case_empty_root(ctx) -> dict:
    root, cfg_path = prepare(ctx["root"], ctx["product"], ctx["python"], with_ledger=False)
    result = _upgrade(root, ctx["product"])
    checks = {"status": result.get("status"), "ok": result.get("ok"),
              "code": result.get("code"), "verify_ok": (result.get("verify") or {}).get("ok"),
              "data_state": result.get("data_state"),
              "history_applicable": (result.get("verify") or {}).get("history_applicable")}
    ok = (result.get("ok") is True and result.get("status") == "INITIALIZED"
          and checks["verify_ok"] is True and checks["data_state"] == "EMPTY_INITIALIZED"
          and checks["history_applicable"] is False)
    marker_path = root / ".ahmig" / "authorization_epoch.json"
    marker = json.loads(marker_path.read_text(encoding="utf-8")) if marker_path.is_file() else {}
    checks["marker"] = {"data_state": marker.get("data_state"),
                        "legacy_approval_count": marker.get("legacy_approval_count"),
                        "data_epoch": marker.get("data_epoch")}
    ok = ok and marker.get("legacy_approval_count") == 0 and marker.get("data_state") == "EMPTY_INITIALIZED"
    # A fresh, never-used root must still be usable by the product gate.
    from src.n02 import epoch_gate
    state = epoch_gate.status(root)
    checks["gate"] = {"ok": state.get("ok"), "code": state.get("code")}
    ok = ok and state.get("ok") is True
    return {"ok": ok, "checks": checks}


def case_legacy_denied(ctx) -> dict:
    from src.n02 import approval, config as n02config, controller, epoch_gate, store as store_mod
    root, cfg_path = prepare(ctx["root"], ctx["product"], ctx["python"])
    before = _legacy_state(root / "n02" / "var" / "n02.db")
    up = _upgrade(root, ctx["product"])
    cfg = n02config.load(Path(cfg_path))
    store = store_mod.open_store(cfg.ledger)
    try:
        gate = approval.check_executable(cfg, store, LEGACY_TASK)
        authz = controller.authorize(cfg, store.task(LEGACY_TASK), root / "workspace")
        error = None
        try:
            controller.execute(cfg, store, LEGACY_TASK)
        except Exception as exc:  # noqa: BLE001
            error = {"type": type(exc).__name__, "code": getattr(exc, "code", None),
                     "message": str(exc)[:400]}
        after = _legacy_state(cfg.ledger)
        begin = None
        try:
            store.begin_execution(LEGACY_TASK, approval_digest=before["digest"],
                                  epoch_token=epoch_gate.current_token(cfg))
            begin = {"refused": False}
        except Exception as exc:  # noqa: BLE001
            begin = {"refused": True, "code": getattr(exc, "code", None)}
        after_begin = _legacy_state(cfg.ledger)
        workspace_exists = (root / "projects" / "acme" / "tasks" / LEGACY_TASK).exists()
    finally:
        store.close()
    checks = {
        "migration": {"ok": up.get("ok"), "status": up.get("status")},
        "check_executable": gate,
        "authorize": {"allowed": authz.get("allowed"), "code": authz.get("code")},
        "execute_error": error,
        "state_after": after,
        "workspace_created": workspace_exists,
        "begin_execution": begin,
        "state_after_begin": after_begin,
    }
    ok = (up.get("ok") is True
          and gate.get("code") == "LEGACY_APPROVAL_NOT_EXECUTABLE"
          and authz.get("allowed") is False and authz.get("code") == "LEGACY_APPROVAL_NOT_EXECUTABLE"
          and (error or {}).get("code") == "LEGACY_APPROVAL_NOT_EXECUTABLE"
          and after["state"] == "APPROVED" and after["started"] is None
          and after["launches"] == before["launches"]
          and after["execute_start_events"] == 0
          and not workspace_exists
          and begin.get("refused") is True
          and begin.get("code") == "LEGACY_APPROVAL_NOT_EXECUTABLE"
          and after_begin["state"] == "APPROVED")
    return {"ok": ok, "checks": checks}


def case_reapprove_allowed(ctx) -> dict:
    from src.n02 import approval, config as n02config, controller, protocol, store as store_mod
    root, cfg_path = prepare(ctx["root"], ctx["product"], ctx["python"])
    up = _upgrade(root, ctx["product"])
    cfg = n02config.load(Path(cfg_path))
    store = store_mod.open_store(cfg.ledger)
    try:
        task_id = _submit_new(cfg, store, protocol)
        preview = approval.preview(cfg, store, task_id, approved_by="owner@host",
                                   expires_seconds=3600)
        approved = approval.approve(cfg, store, task_id, approved_by="owner@host",
                                    expires_seconds=3600,
                                    expected_digest=preview["approval_digest"],
                                    console="af05-r2 test console")
        gate = approval.check_executable(cfg, store, task_id)
        legacy = approval.check_executable(cfg, store, LEGACY_TASK)
        authz = controller.authorize(cfg, store.task(task_id), root / "workspace")
    finally:
        store.close()
    epoch_bound = (approved.get("binding") or {}).get("authorization_epoch") or {}
    checks = {
        "migration": {"ok": up.get("ok"), "status": up.get("status")},
        "preview_digest": preview["approval_digest"],
        "approved_digest": approved["approval_digest"],
        "epoch_bound": {k: epoch_bound.get(k) for k in ("epoch", "migrated_at", "marker_sha256")},
        "gate": {"ok": gate.get("ok"), "code": gate.get("code")},
        "legacy_gate": {"ok": legacy.get("ok"), "code": legacy.get("code")},
        "authorize": {"allowed": authz.get("allowed"), "code": authz.get("code")},
        "digest_differs_from_legacy": approved["approval_digest"] != "sha256:legacy-approval-digest",
        "binding_has_epoch": "authorization_epoch" in (approved.get("binding") or {}),
    }
    ok = (up.get("ok") is True
          and checks["binding_has_epoch"] and epoch_bound.get("epoch") == 402
          and gate.get("ok") is True and gate.get("code") == "APPROVED_AND_STABLE"
          and legacy.get("code") == "LEGACY_APPROVAL_NOT_EXECUTABLE"
          and authz.get("code") not in EPOCH_CODES)
    return {"ok": ok, "checks": checks}


def _post_root(ctx, mutate) -> dict:
    from src.n02 import approval, config as n02config, store as store_mod
    root, cfg_path = prepare(ctx["root"], ctx["product"], ctx["python"])
    up = _upgrade(root, ctx["product"])
    cfg = n02config.load(Path(cfg_path))
    detail = mutate(root, cfg)
    store = store_mod.open_store(cfg.ledger)
    try:
        gate_legacy = approval.check_executable(cfg, store, LEGACY_TASK)
        store_reachable = True
    except Exception as exc:  # noqa: BLE001
        gate_legacy = {"code": getattr(exc, "code", type(exc).__name__)}
        store_reachable = False
    finally:
        store.close()
    return {"ok": up.get("ok") is True, "gate": gate_legacy, "mutation": detail,
            "store_reachable": store_reachable}


def case_epoch_missing(ctx) -> dict:
    def mutate(root, cfg):
        path = root / ".ahmig" / "authorization_epoch.json"
        path.unlink()
        return {"removed": str(path)}
    out = _post_root(ctx, mutate)
    ok = out["ok"] and out["gate"].get("code") == "AUTHORIZATION_EPOCH_MISSING"
    return {"ok": bool(ok), "checks": out}


def case_epoch_corrupt(ctx) -> dict:
    def mutate(root, cfg):
        path = root / ".ahmig" / "authorization_epoch.json"
        path.write_text("{not json", encoding="utf-8")
        return {"wrote": str(path)}
    out = _post_root(ctx, mutate)
    ok = out["gate"].get("code") == "AUTHORIZATION_EPOCH_CORRUPT"
    return {"ok": bool(ok), "checks": out}


def case_epoch_tampered(ctx) -> dict:
    def mutate(root, cfg):
        import sqlite3
        conn = sqlite3.connect(str(cfg.ledger))
        try:
            conn.execute("UPDATE tasks SET approval_digest='sha256:rewritten' WHERE task_id=?",
                         (LEGACY_TASK,))
            conn.commit()
        finally:
            conn.close()
        return {"rewrote": LEGACY_TASK}
    out = _post_root(ctx, mutate)
    ok = out["gate"].get("code") == "AUTHORIZATION_EPOCH_TAMPERED"
    return {"ok": bool(ok), "checks": out}


def case_epoch_rolled_back(ctx) -> dict:
    from src.n02 import approval, config as n02config, store as store_mod
    from ahmig import upgrade
    root, cfg_path = prepare(ctx["root"], ctx["product"], ctx["python"])
    db = root / "n02" / "var" / "n02.db"
    before = _legacy_state(db)
    up = _upgrade(root, ctx["product"])
    cfg = n02config.load(Path(cfg_path))
    rb = upgrade({"mode": "rollback", "data_root": str(root)})
    store = store_mod.open_store(cfg.ledger)
    try:
        gate = approval.check_executable(cfg, store, LEGACY_TASK)
    finally:
        store.close()
    after = _legacy_state(db)
    checks = {
        "migration_ok": up.get("ok"),
        "rollback_ok": rb.get("ok"), "rollback_status": rb.get("status"),
        "byte_level": (rb.get("byte_level") or {}),
        "gate": {"ok": gate.get("ok"), "code": gate.get("code")},
        "row_restored": {"before": before, "after": after},
        "marker_present": (root / ".ahmig" / "authorization_epoch.json").exists(),
        "data_epoch_present": (root / ".ahmig" / "data_epoch.json").exists(),
        "tombstone": (root / ".ahmig" / "ROLLBACK_STATE.json").is_file(),
    }
    ok = (rb.get("ok") is True
          and gate.get("code") == "AUTHORIZATION_EPOCH_ROLLED_BACK"
          and checks["marker_present"] is False and checks["data_epoch_present"] is False
          and checks["tombstone"] is True
          and after["state"] == "APPROVED" and after["digest"] == before["digest"]
          and (rb.get("byte_level") or {}).get("byte_identical") is True)
    return {"ok": bool(ok), "checks": checks}


def case_active_wal(ctx) -> dict:
    """A committed-but-not-checkpointed WAL must be part of the snapshot."""
    root, cfg_path = prepare(ctx["root"], ctx["product"], ctx["python"])
    db = root / "n02" / "var" / "n02.db"
    boot = (
        "import os,sqlite3,sys\n"
        "p=sys.argv[1]\n"
        "c=sqlite3.connect(p,isolation_level=None)\n"
        "c.execute('PRAGMA journal_mode=WAL')\n"
        "c.execute('PRAGMA wal_autocheckpoint=0')\n"
        "c.execute('BEGIN')\n"
        "c.execute(\"UPDATE tasks SET goal='wal-pending' WHERE task_id='%s'\")\n"
        "c.execute('COMMIT')\n"
        "os._exit(0)\n" % LEGACY_TASK)
    subprocess.run([sys.executable, "-c", boot, str(db)], check=True,
                   env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    wal = Path(str(db) + "-wal")
    wal_size = wal.stat().st_size if wal.is_file() else 0
    before = _legacy_state(db)
    up = _upgrade(root, ctx["product"])
    after = _legacy_state(db)
    from ahmig import upgrade as _up
    rb = _up({"mode": "rollback", "data_root": str(root)})
    restored = _legacy_state(db)
    checks = {
        "wal_bytes": wal_size,
        "migration": {"ok": up.get("ok"), "status": up.get("status")},
        "row_visible_before": before, "row_visible_after": after,
        "rollback_ok": rb.get("ok"),
        "byte_identical": (rb.get("byte_level") or {}).get("byte_identical"),
        "sidecars_after": [(p.name, p.stat().st_size) for p in
                           (Path(str(db) + s) for s in ("", "-wal", "-shm")) if p.is_file()],
        "row_restored": restored,
    }
    ok = (wal_size > 0 and up.get("ok") is True
          and checks["byte_identical"] is True
          and restored["digest"] == before["digest"])
    return {"ok": bool(ok), "checks": checks}


def case_pre_n041_single_writer(ctx) -> dict:
    root, cfg_path = prepare(ctx["root"], ctx["product"], ctx["python"], pre_n041=True)
    up = _upgrade(root, ctx["product"])
    units = {u["unit"]: u for u in (up.get("units") or [])}
    ledger_unit = units.get("n02.task_ledger") or {}
    ledger_res = ledger_unit.get("result") or {}
    history_unit = units.get("n02.history") or {}
    history_res = history_unit.get("result") or {}
    ae04 = history_res.get("ae04") or {}
    checks = {
        "migration": {"ok": up.get("ok"), "status": up.get("status"), "code": up.get("code")},
        "ledger_unit": {k: ledger_res.get(k) for k in (
            "status", "writer", "delegated", "single_writer", "delta",
            "contract_source", "contract_columns")},
        "history_unit_status": history_res.get("status"),
        "history_writer": history_res.get("writer"),
        "ae04_columns_added": ((ae04.get("report") or {}).get("schema") or {}).get("columns_added")
                              if isinstance((ae04.get("report") or {}).get("schema"), dict)
                              else (ae04.get("report") or {}).get("columns_added"),
    }
    delta = (ledger_res.get("delta") or {})
    ok = (up.get("ok") is True
          and ledger_res.get("status") == "MIGRATED"
          and (ledger_res.get("writer") or "").endswith("TaskStore._migrate")
          and ledger_res.get("delegated") is True
          and delta.get("row_values_unchanged") is True
          and (history_res.get("writer") or "").endswith("history_migrate.apply"))
    collision = set(checks["ae04_columns_added"] or []) & set(
        ledger_res.get("contract_columns") or [])
    checks["n041_collision"] = sorted(collision)
    ok = ok and not collision
    return {"ok": bool(ok), "checks": checks}


def case_repeat_migration(ctx) -> dict:
    root, cfg_path = prepare(ctx["root"], ctx["product"], ctx["python"])
    first = _upgrade(root, ctx["product"])
    second = _upgrade(root, ctx["product"])
    from ahmig import fsutil
    checks = {
        "first": {"ok": first.get("ok"), "status": first.get("status")},
        "second": {"ok": second.get("ok"), "status": second.get("status"),
                   "code": second.get("code")},
        "marker_after": fsutil.sha256_file(root / ".ahmig" / "authorization_epoch.json"),
        "preserved": (first.get("preserve") or {}).get("ok") if first.get("preserve") else None,
    }
    ok = (first.get("ok") is True and second.get("ok") is True
          and second.get("status") in ("ALREADY_CURRENT", "MIGRATED"))
    return {"ok": bool(ok), "checks": checks}


RUNNERS = {
    "empty_root": case_empty_root,
    "legacy_denied": case_legacy_denied,
    "reapprove_allowed": case_reapprove_allowed,
    "epoch_missing": case_epoch_missing,
    "epoch_corrupt": case_epoch_corrupt,
    "epoch_tampered": case_epoch_tampered,
    "epoch_rolled_back": case_epoch_rolled_back,
    "active_wal": case_active_wal,
    "pre_n041_single_writer": case_pre_n041_single_writer,
    "repeat_migration": case_repeat_migration,
}


# ------------------------------------------------------------------------- main
def isolated_product(product: Path, work: Path) -> Path:
    """Keep the installed declaration and production data entirely untouched.

    Migration cases deliberately exercise managed-root gates, so they need a
    program copy without the installation's unrelated data-root declaration.
    The original resolver and epoch checks still run against actual files.
    """
    product = product.resolve()
    declaration = product / 'config/data_root.json'
    if not declaration.is_file():
        return product
    snapshot = work.resolve() / 'program-snapshot'
    if snapshot.exists():
        raise RuntimeError('AF05 program snapshot already exists; choose a new --work')
    if snapshot.is_relative_to(product):
        raise RuntimeError('AF05 installed-product work must be outside its program tree')

    omitted_dirs = {'.git', '.venv', '__pycache__', 'runtime', 'node_modules',
                    'wheels', '.af04_state', '.af04_backup', '.codex', '.agents',
                    'private', 'secrets', 'credentials', '.ssh', '.gnupg',
                    'projects', 'workspace', 'evidence', 'runs', 'workers',
                    '.context_store'}
    omitted_names = {'.env', 'auth.json', 'tokens.json', 'credentials.json',
                     'secrets.json', 'first_run.receipt.json'}
    root_configs = {'config.json', 'config.local.json', 'runtime.conf.json'}
    def ignore(folder, names):
        parent = Path(folder)
        ignored = set()
        for name in names:
            path = parent / name
            if (name.lower() in omitted_dirs or name.lower() in omitted_names
                    or name.lower().startswith('.env.') or path.is_symlink()
                    or path.is_junction()
                    or path.suffix.lower() in {'.pem', '.key', '.pfx', '.p12', '.kdbx'}
                    or (parent == product and (name.lower() in root_configs
                        or name.lower() in {'data', 'logs', 'temp', 'state', 'backups', 'var'}))
                    or (parent == product / 'config' and name == 'data_root.json')):
                ignored.add(name)
        return ignored
    shutil.copytree(product, snapshot, ignore=ignore)
    print('AF05 isolated program snapshot: %s' % snapshot)
    return snapshot


def run_case(name: str, product: Path, work: Path) -> dict:
    _install_socket_guard()
    for entry in (str(product), str(TOOL)):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    ctx = {"root": work / ("root_" + name), "product": product,
           "python": Path(sys.executable)}
    if ctx["root"].exists():
        shutil.rmtree(ctx["root"])
    started = __import__("time").time()
    try:
        out = RUNNERS[name](ctx)
    except Exception:  # noqa: BLE001
        out = {"ok": False, "error": traceback.format_exc()[-4000:], "checks": {}}
    out["case"] = name
    out["seconds"] = round(__import__("time").time() - started, 2)
    out["network_connects"] = _NET["connects"]
    out["ok"] = bool(out.get("ok")) and _NET["connects"] == 0
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--product", required=True)
    parser.add_argument("--work", default=None)
    parser.add_argument("--case", default=None)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    product = Path(args.product).resolve()
    if args.case:
        work = Path(args.work)
        result = run_case(args.case, product, work)
        sys.stdout.write("AF05RESULT" + json.dumps(result, ensure_ascii=False, default=str))
        return 0 if result["ok"] else 1

    work = Path(args.work or tempfile.mkdtemp(prefix="af05-r2-product-"))
    work.mkdir(parents=True, exist_ok=True)
    product = isolated_product(product, work)
    rows = []
    for name in CASES:
        case_work = work / name
        case_work.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", str(Path(__file__).resolve()),
             "--product", str(product), "--work", str(case_work), "--case", name],
            capture_output=True, text=True, timeout=900,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        text = proc.stdout or ""
        index = text.rfind("AF05RESULT")
        if index < 0:
            row = {"case": name, "ok": False,
                   "error": (text + "\n" + (proc.stderr or ""))[-4000:]}
        else:
            row = json.loads(text[index + len("AF05RESULT"):])
        rows.append(row)
        print("%-26s %s %6.1fs %s" % (name, "PASS" if row.get("ok") else "FAIL",
                                      row.get("seconds", 0),
                                      "" if row.get("ok") else json.dumps(
                                          row.get("checks") or row.get("error"), ensure_ascii=False)[:600]))
    summary = {"schema": "agenthub.af05r2.product_integration/1",
               "cases": rows, "total": len(rows),
               "passed": sum(1 for r in rows if r.get("ok")),
               "failed": [r["case"] for r in rows if not r.get("ok")],
               "network_connects": sum(r.get("network_connects", 0) for r in rows)}
    if args.out:
        Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                                  encoding="utf-8", newline="\n")
    print(json.dumps({"passed": summary["passed"], "total": summary["total"],
                      "failed": summary["failed"], "network": summary["network_connects"]}))
    return 0 if not summary["failed"] else 1


if __name__ == "__main__":
    sys.exit(main())
