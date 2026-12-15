#!/usr/bin/env python3
"""Repro: quarantine_expired only quarantines RUNNING steps, not PENDING work.

Run against a worktree containing B03 (3e909bc / 7ebfe40) or the B01+B03 merge:
    python -B audit/r17_b07/repro_b03_quarantine_pending.py \
        --repo <merge-worktree>
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    args = ap.parse_args()
    repo = Path(args.repo).resolve()
    sys.path.insert(0, str(repo))
    sys.path.insert(0, str(repo / "engine"))
    os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
    os.environ["AGENTHUB_TEST_DATA_ROOT"] = tempfile.mkdtemp(
        prefix="r17-b07-quarantine-data-", dir=str(repo.parent))
    import plan_store as store
    from _orphan_recovery import quarantine_expired
    from plan_scheduler import BoundedDagExecutor

    tmp = Path(tempfile.mkdtemp(prefix="r17-b07-quarantine-", dir=str(repo.parent)))
    db = str(tmp / "plan.sqlite")
    conn = store.connect(store.init_plan_db(db))
    with conn:
        conn.execute(
            """INSERT INTO plans (plan_id,plan_version,plan_sha256,plan_md_sha256,
                   total_launches,status,owner_token,lease_expires_at,lease_epoch)
               VALUES ('p','1','fake','fake',2,'RUNNING','old',?,'1')""",
            (time.time() + 1000,),
        )
        for i, sid in enumerate("ab"):
            conn.execute(
                """INSERT INTO plan_steps (plan_id,step_id,seq,route_level,execution_mode,
                       task_type,contract_json,status,launches_cap)
                   VALUES ('p',?,?,'L0','LOCAL_DETERMINISTIC','fake',
                           '{"dependencies":[]}','PENDING',1)""",
                (sid, i),
            )
    store.try_start_step(conn, "p", "a", "old", epoch=1, attempt_id="att-a")
    with conn:
        conn.execute("UPDATE plans SET lease_expires_at=1")

    before = {r["step_id"]: r["status"] for r in store.all_steps(conn, "p")}
    quarantined = quarantine_expired(conn, "p", 1)
    after = {r["step_id"]: r["status"] for r in store.all_steps(conn, "p")}
    plan_status = store.get_plan(conn, "p")["status"]

    lease = store.acquire_plan_lease(conn, "p", "new", 60)
    try:
        row = store.try_start_step(conn, "p", "b", "new", epoch=lease["epoch"],
                                   attempt_id="att-b")
        started_b = row["status"]
    except Exception as exc:  # noqa: BLE001
        started_b = "%s: %s" % (type(exc).__name__, exc)

    executed: list[str] = []

    class Spec:
        steps = [
            {"step_id": "a", "seq": 0, "execution_mode": "LOCAL_DETERMINISTIC",
             "dependencies": []},
            {"step_id": "b", "seq": 1, "execution_mode": "LOCAL_DETERMINISTIC",
             "dependencies": []},
        ]

    executor = BoundedDagExecutor(
        Spec(), max_concurrency=1,
        read_status=lambda sid: store.get_step(conn, "p", sid)["status"],
        run_step=lambda st: executed.append(st["step_id"]) or "COMPLETED",
        mark_blocked=lambda *a: None,
    )
    report = executor.run()
    print({
        "before": before,
        "quarantined": quarantined,
        "after": after,
        "plan_status": plan_status,
        "new_lease_epoch": lease["epoch"],
        "pending_step_b_after_quarantine": started_b,
        "executor_executed": executed,
        "executor_steps_executed": report["steps_executed"],
    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
