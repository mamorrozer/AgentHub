#!/usr/bin/env python3
"""R17-C01 cross-process repro: a fresh executor cannot run a quarantined plan.

Parent process places a recovery quarantine after a scheduler lost its lease.
A child process -- with its own SQLite connection, a brand-new owner token and
a freshly acquired lease epoch -- then invokes the real PlanRunner execution
gate.  Expected: it is refused with RECOVERY_REQUIRED and executes zero steps.

Synthetic plan store only.  No provider, no real user data.
"""
from __future__ import annotations

import argparse
import multiprocessing as mp
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace


def _child_execute(db_path: str, plan_id: str, queue) -> None:
    """Fresh executor: new connection, new owner token, new lease epoch."""
    try:
        sys.path.insert(0, str(Path(db_path).parent.parent))
        sys.path.insert(0, os.environ["R17C01_ENGINE"])
        import plan_store as store
        from plan_runner import PlanRunner

        conn = store.connect(db_path)
        owner = "new-executor-" + str(os.getpid())
        lease = store.acquire_plan_lease(conn, plan_id, owner, 60)

        runner = PlanRunner.__new__(PlanRunner)
        runner.spec = SimpleNamespace(
            plan_id=plan_id, version="1", fingerprint="fake",
            md_sha256="fake", md_semantic_sha256="fake",
            steps=[], budget={"total_launches": 2},
        )
        runner._owner_token = owner
        runner._lease_epoch = int(lease["epoch"])
        runner.max_concurrency = 1
        runner.l1_parallel = False

        start = {r["step_id"]: r["status"] for r in store.all_steps(conn, plan_id)}
        result = runner._execute_locked(conn, ["a", "b"], 60.0)
        end = {r["step_id"]: r["status"] for r in store.all_steps(conn, plan_id)}
        queue.put({
            "child_lease_epoch": lease["epoch"],
            "result_status": result.get("status"),
            "error_code": result.get("error_code"),
            "requires_manual_reconcile": result.get("requires_manual_reconcile"),
            "status_before": start,
            "status_after": end,
        })
        conn.close()
    except BaseException as exc:  # noqa: BLE001 - surface any failure to parent
        queue.put({"child_error": "%s: %s" % (type(exc).__name__, exc)})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True, help="worktree root containing engine/")
    args = ap.parse_args()
    repo = Path(args.repo).resolve()
    engine = str(repo / "engine")
    os.environ["R17C01_ENGINE"] = engine
    sys.path.insert(0, engine)
    sys.path.insert(0, str(repo))

    import plan_store as store
    from _orphan_recovery import quarantine_expired

    data = Path(tempfile.mkdtemp(prefix="r17-c01-xproc-", dir=str(repo.parent)))
    db = str(data / "plan.sqlite")
    conn = store.connect(store.init_plan_db(db))
    with conn:
        conn.execute(
            """INSERT INTO plans (plan_id,plan_version,plan_sha256,plan_md_sha256,
                   total_launches,status,owner_token,lease_expires_at,lease_epoch)
               VALUES ('p','1','fake','fake',2,'RUNNING','old',?,'1')""",
            (time.time() + 1000,))
        for i, sid in enumerate("ab"):
            conn.execute(
                """INSERT INTO plan_steps (plan_id,step_id,seq,route_level,execution_mode,
                       task_type,contract_json,status,launches_cap)
                   VALUES ('p',?,?,'L0','LOCAL_DETERMINISTIC','fake','{\"dependencies\":[]}',
                           'PENDING',1)""", (sid, i))
    store.try_start_step(conn, "p", "a", "old", epoch=1, attempt_id="att-a")
    with conn:
        conn.execute("UPDATE plans SET lease_expires_at=1")

    quarantined = quarantine_expired(conn, "p", 1)
    before = store.get_plan(conn, "p")["status"]

    ctx = mp.get_context("spawn")
    queue = ctx.Queue()
    proc = ctx.Process(target=_child_execute, args=(db, "p", queue))
    proc.start()
    child = queue.get(timeout=30)
    proc.join(timeout=30)

    after = store.get_plan(conn, "p")["status"]
    report = {
        "parent_quarantined_steps": quarantined,
        "parent_plan_status_before_child": before,
        "child": child,
        "parent_plan_status_after_child": after,
    }
    print(report)
    ok = (
        child.get("result_status") == "RECOVERY_REQUIRED"
        and child.get("error_code") == "PLAN_QUARANTINED"
        and child.get("status_before") == {"a": "UNCERTAIN", "b": "BLOCKED"}
        and child.get("status_after") == {"a": "UNCERTAIN", "b": "BLOCKED"}
        and after == "RECOVERY_REQUIRED"
    )
    print("C01_XPROC_RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
