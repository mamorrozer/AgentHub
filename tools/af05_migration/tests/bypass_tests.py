# -*- coding: utf-8 -*-
"""AF01-R3 / v0.4.2 — authorization-epoch bypass negatives on the real product.

AF05-R2 left one documented hole: ``TaskStore.begin_execution`` enforced the
epoch only when the caller *chose* to pass ``epoch_token``.  Omitting it (or
passing ``None``) fell back to the legacy SQL conditions, so a low-level caller
could start a pre-migration approval on a managed data root.

This suite proves the closed behaviour on the real product modules and a
synthetic v0.4.1 root (no real user data):

* no token / explicit None / old token / tampered / deleted epoch / deleted
  meta / rollback replay / check-vs-commit race  -> refusal, no state change,
  no ``execute_start`` event, no workspace;
* a legitimate post-migration re-approval still executes;
* an empty, freshly initialized root stays usable.

Every case runs in its own process via ``--case``; the runner only ever writes
inside the synthetic root under ``--work``.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from product_integration import (  # noqa: E402
    CASES as _R2_CASES, LEGACY_TASK, PROJECT_ID, _legacy_state, _submit_new,
    _upgrade, _install_socket_guard, _NET, prepare, isolated_product,
)

TOOL = HERE.parent.parent
NEW_TASK = "N02-R3-EPOCH-01"


def _codes():
    from src.n02 import epoch_gate
    return epoch_gate


def _events(db: Path, action: str) -> int:
    import sqlite3
    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        return conn.execute("SELECT COUNT(*) FROM events WHERE action=?",
                            (action,)).fetchone()[0]
    finally:
        conn.close()


def _begin(store, task_id, digest, token, *, sentinel="unset"):
    """Call begin_execution, returning the refusal code or 'OK'."""
    kwargs = {"approval_digest": digest}
    if sentinel != "unset":
        kwargs["epoch_token"] = token
    try:
        store.begin_execution(task_id, **kwargs)
        return "OK"
    except Exception as exc:  # noqa: BLE001 - the code is the assertion
        return getattr(exc, "code", None) or type(exc).__name__


def _base(ctx):
    from src.n02 import config as n02config, store as store_mod
    root, cfg_path = prepare(ctx["root"], ctx["product"], ctx["python"])
    db = root / "n02" / "var" / "n02.db"
    before = _legacy_state(db)
    up = _upgrade(root, ctx["product"])
    cfg = n02config.load(Path(cfg_path))
    store = store_mod.open_store(cfg.ledger)
    return root, cfg, store, db, before, up


# --------------------------------------------------------------------- cases
def case_no_token(ctx) -> dict:
    root, cfg, store, db, before, up = _base(ctx)
    try:
        code = _begin(store, LEGACY_TASK, before["digest"], None)
        after = _legacy_state(db)
        events = _events(db, "execute_start")
        workspace = (root / "projects" / "acme" / "tasks" / LEGACY_TASK).exists()
    finally:
        store.close()
    ok = (up.get("ok") is True and code == "AUTHORIZATION_EPOCH_REQUIRED"
          and after["state"] == "APPROVED" and after["started"] is None
          and events == 0 and not workspace)
    return {"ok": ok, "checks": {"code": code, "state": after["state"],
                                 "execute_start": events, "workspace": workspace}}


def case_explicit_none(ctx) -> dict:
    root, cfg, store, db, before, up = _base(ctx)
    try:
        code = _begin(store, LEGACY_TASK, before["digest"], None, sentinel="set")
        after = _legacy_state(db)
        events = _events(db, "execute_start")
    finally:
        store.close()
    ok = (up.get("ok") is True and code == "AUTHORIZATION_EPOCH_REQUIRED"
          and after["state"] == "APPROVED" and events == 0)
    return {"ok": ok, "checks": {"code": code, "state": after["state"], "events": events}}


def case_old_token(ctx) -> dict:
    root, cfg, store, db, before, up = _base(ctx)
    try:
        token = _codes().current_token(cfg)
        marker = root / ".ahmig" / "authorization_epoch.json"
        payload = json.loads(marker.read_text(encoding="utf-8"))
        # same semantics, different bytes -> a different epoch token
        marker.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        code = _begin(store, LEGACY_TASK, before["digest"], token, sentinel="set")
        after = _legacy_state(db)
        events = _events(db, "execute_start")
    finally:
        store.close()
    ok = (up.get("ok") is True and code == "AUTHORIZATION_EPOCH_CHANGED"
          and after["state"] == "APPROVED" and events == 0)
    return {"ok": ok, "checks": {"code": code, "state": after["state"], "events": events}}


def case_tampered_epoch(ctx) -> dict:
    root, cfg, store, db, before, up = _base(ctx)
    try:
        token = _codes().current_token(cfg)
        marker = root / ".ahmig" / "authorization_epoch.json"
        payload = json.loads(marker.read_text(encoding="utf-8"))
        payload["legacy_evidence_digest"] = "0" * 64
        marker.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        code = _begin(store, LEGACY_TASK, before["digest"], token, sentinel="set")
        after = _legacy_state(db)
        events = _events(db, "execute_start")
    finally:
        store.close()
    ok = (up.get("ok") is True and code == "AUTHORIZATION_EPOCH_TAMPERED"
          and after["state"] == "APPROVED" and events == 0)
    return {"ok": ok, "checks": {"code": code, "state": after["state"], "events": events}}


def case_deleted_epoch(ctx) -> dict:
    root, cfg, store, db, before, up = _base(ctx)
    try:
        token = _codes().current_token(cfg)
        (root / ".ahmig" / "authorization_epoch.json").unlink()
        code = _begin(store, LEGACY_TASK, before["digest"], token, sentinel="set")
        code2 = _begin(store, LEGACY_TASK, before["digest"], None)
        after = _legacy_state(db)
        events = _events(db, "execute_start")
    finally:
        store.close()
    ok = (up.get("ok") is True and code == "AUTHORIZATION_EPOCH_MISSING"
          and code2 == "AUTHORIZATION_EPOCH_MISSING"
          and after["state"] == "APPROVED" and events == 0)
    return {"ok": ok, "checks": {"code": code, "code_without_token": code2,
                                 "state": after["state"], "events": events}}


def case_meta_missing_with_approvals(ctx) -> dict:
    """Deleting data_root.meta.json must not turn the gate into a bypass."""
    root, cfg, store, db, before, up = _base(ctx)
    try:
        token = _codes().current_token(cfg)
        (root / "data_root.meta.json").unlink()
        code = _begin(store, LEGACY_TASK, before["digest"], None)
        code2 = _begin(store, LEGACY_TASK, before["digest"], token, sentinel="set")
        after = _legacy_state(db)
        events = _events(db, "execute_start")
        status = _codes().status(root)
    finally:
        store.close()
    ok = (up.get("ok") is True and code == "AUTHORIZATION_EPOCH_REQUIRED"
          and code2 != "OK" and after["state"] == "APPROVED" and events == 0
          and status.get("ok") is True)
    return {"ok": ok, "checks": {"code": code, "code_with_token": code2,
                                 "gate": status.get("code"), "state": after["state"],
                                 "events": events}}


def case_rollback_replay(ctx) -> dict:
    root, cfg, store, db, before, up = _base(ctx)
    from ahmig import upgrade
    try:
        token = _codes().current_token(cfg)
        store.close()
        rb = upgrade({"mode": "rollback", "data_root": str(root)})
        from src.n02 import store as store_mod
        store = store_mod.open_store(cfg.ledger)
        code = _begin(store, LEGACY_TASK, before["digest"], token, sentinel="set")
        after = _legacy_state(db)
        events = _events(db, "execute_start")
    finally:
        store.close()
    ok = (up.get("ok") is True and rb.get("ok") is True
          and code == "AUTHORIZATION_EPOCH_ROLLED_BACK"
          and after["state"] == "APPROVED" and events == 0)
    return {"ok": ok, "checks": {"code": code, "rollback": rb.get("status"),
                                 "state": after["state"], "events": events}}


def case_check_commit_race(ctx) -> dict:
    """The epoch changes after the pre-check: the transition must roll back.

    Uses a *legitimate post-migration* approval (the legacy one is already
    denied earlier), then makes the post-UPDATE token read return a different
    epoch.  The task must stay APPROVED and no execute_start may be written.
    """
    from src.n02 import approval, config as n02config, protocol
    root, cfg, store, db, before, up = _base(ctx)
    try:
        task_id = _submit_new(cfg, store, protocol, task_id=NEW_TASK)
        preview = approval.preview(cfg, store, task_id, approved_by="owner@host",
                                   expires_seconds=3600)
        approved = approval.approve(cfg, store, task_id, approved_by="owner@host",
                                    expires_seconds=3600,
                                    expected_digest=preview["approval_digest"],
                                    console="r3 race test")
    finally:
        store.close()
    from src.n02 import store as store_mod
    store = store_mod.open_store(cfg.ledger)
    gate = _codes()
    original = gate.current_token
    token = gate.current_token(cfg)
    calls = {"n": 0}

    def flaky(target=None, *, conn=None):
        calls["n"] += 1
        return "f" * 64

    try:
        gate.current_token = flaky
        code = _begin(store, task_id, approved["approval_digest"], token, sentinel="set")
        state = store.task(task_id)["state"]
        started = store.task(task_id)["execution_started_at"]
        events = _events(db, "execute_start")
    finally:
        gate.current_token = original
        store.close()
    ok = (up.get("ok") is True and code == "AUTHORIZATION_EPOCH_CHANGED"
          and state == "APPROVED" and started is None and events == 0)
    return {"ok": ok, "checks": {"code": code, "state": state,
                                 "started": started, "events": events}}


def case_reapprove_allowed(ctx) -> dict:
    from src.n02 import approval, config as n02config, protocol, store as store_mod
    root, cfg_path = prepare(ctx["root"], ctx["product"], ctx["python"])
    db = root / "n02" / "var" / "n02.db"
    up = _upgrade(root, ctx["product"])
    cfg = n02config.load(Path(cfg_path))
    store = store_mod.open_store(cfg.ledger)
    try:
        task_id = _submit_new(cfg, store, protocol, task_id=NEW_TASK)
        preview = approval.preview(cfg, store, task_id, approved_by="owner@host",
                                   expires_seconds=3600)
        approved = approval.approve(cfg, store, task_id, approved_by="owner@host",
                                    expires_seconds=3600,
                                    expected_digest=preview["approval_digest"],
                                    console="r3 epoch test")
        token = _codes().current_token(cfg)
        code = _begin(store, task_id, approved["approval_digest"], token, sentinel="set")
        state = store.task(task_id)["state"]
        legacy = _begin(store, LEGACY_TASK, _legacy_state(db)["digest"], token,
                        sentinel="set")
    finally:
        store.close()
    ok = (up.get("ok") is True and code == "OK" and state == "RUNNING"
          and legacy == "LEGACY_APPROVAL_NOT_EXECUTABLE")
    return {"ok": ok, "checks": {"begin": code, "state": state, "legacy": legacy}}


def case_empty_root_gate(ctx) -> dict:
    root, cfg_path = prepare(ctx["root"], ctx["product"], ctx["python"], with_ledger=False)
    up = _upgrade(root, ctx["product"])
    gate = _codes().status(root)
    from src.n02 import config as n02config, store as store_mod
    cfg = n02config.load(Path(cfg_path))
    store = store_mod.open_store(cfg.ledger)
    try:
        code = _begin(store, "N02-DOES-NOT-EXIST", "sha256:none", None)
    finally:
        store.close()
    ok = (up.get("ok") is True and up.get("status") == "INITIALIZED"
          and gate.get("ok") is True and code == "NOT_FOUND")
    return {"ok": ok, "checks": {"migration": up.get("status"), "gate": gate.get("code"),
                                 "unknown_task": code}}


CASES = {
    "no_token": case_no_token,
    "explicit_none": case_explicit_none,
    "old_token": case_old_token,
    "tampered_epoch": case_tampered_epoch,
    "deleted_epoch": case_deleted_epoch,
    "meta_missing_with_approvals": case_meta_missing_with_approvals,
    "rollback_replay": case_rollback_replay,
    "check_commit_race": case_check_commit_race,
    "reapprove_allowed": case_reapprove_allowed,
    "empty_root_gate": case_empty_root_gate,
}


# ---------------------------------------------------------------------- main
def run_case(name: str, product: Path, work: Path) -> dict:
    _install_socket_guard()
    for entry in (str(product), str(TOOL)):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    ctx = {"root": work / ("root_" + name), "product": product,
           "python": Path(sys.executable)}
    if ctx["root"].exists():
        shutil.rmtree(ctx["root"])
    started = time.time()
    try:
        out = CASES[name](ctx)
    except Exception:  # noqa: BLE001
        out = {"ok": False, "error": traceback.format_exc()[-4000:], "checks": {}}
    out["case"] = name
    out["seconds"] = round(time.time() - started, 2)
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
    work = Path(args.work or tempfile.mkdtemp(prefix="af05-r3-bypass-"))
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
        print("%-30s %s %6.1fs %s" % (name, "PASS" if row.get("ok") else "FAIL",
                                      row.get("seconds", 0),
                                      "" if row.get("ok") else json.dumps(
                                          row.get("checks") or row.get("error"),
                                          ensure_ascii=False)[:700]))
    summary = {"schema": "agenthub.af01r3.epoch_bypass/1",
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
