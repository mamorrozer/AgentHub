"""Opt-in supervisor experiment. No polling, launching or public registration."""
import time

import plan_store as store


def quarantine_expired(conn, plan_id, expected_epoch):
    """Fence one dead scheduler generation and quarantine all unfinished work.

    Called by the trusted supervisor after discovery, never by a query or a
    worker. Expiry only withdraws authority. It cannot prove process death.
    """
    if store.current_fence() is not None:
        raise store.FenceViolation("worker cannot recover a plan")
    conn.execute("BEGIN IMMEDIATE")
    try:
        plan = store.get_plan(conn, plan_id)
        if (not plan or plan["lease_epoch"] != expected_epoch
                or (plan["owner_token"] and plan["lease_expires_at"] > time.time())):
            conn.rollback()
            return []
        steps = store.stale_running_steps(conn, plan_id)
        if not steps and plan["status"] != "RUNNING":
            conn.rollback()
            return []
        ts = store._now()
        conn.execute(
            """UPDATE plans SET owner_token=NULL, lease_epoch=lease_epoch+1,
               lease_expires_at=0, status='RECOVERY_REQUIRED', updated_at=?
               WHERE plan_id=?""", (ts, plan_id))
        for step in steps:
            conn.execute(
                """UPDATE plan_steps SET status='UNCERTAIN', verdict='UNCERTAIN',
                   ended_at=?, run_id=COALESCE(launch_run_id, run_id),
                   error_code='ORPHANED_RUNNING_REQUIRES_RECONCILE',
                   error_summary='Scheduler lease lost. Verify launch before settlement.'
                   WHERE plan_id=? AND step_id=? AND status='RUNNING'""",
                (ts, plan_id, step["step_id"]))
            store._event(conn, plan_id, step["step_id"], "ORPHANED_RUN_RECOVERED", {
                "by": "supervisor", "reason": "no live lease",
                "attempt_id": step["attempt_id"], "fence_epoch": step["fence_epoch"],
                "run_id": step["launch_run_id"] or step["run_id"],
                "launch_phase": step["launch_phase"],
                "launches_reserved": step["launches_reserved"],
                "launches_used": step["launches_used"],
            }, ts)
        store._event(conn, plan_id, None, "PLAN_STATUS", {
            "status": "RECOVERY_REQUIRED", "previous_epoch": expected_epoch,
            "new_epoch": expected_epoch + 1, "orphan_count": len(steps),
        }, ts)
        conn.commit()
        return [step["step_id"] for step in steps]
    except BaseException:
        conn.rollback()
        raise
