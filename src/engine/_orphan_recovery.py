"""Opt-in supervisor recovery experiment. No polling, launching or public registration.

R17-C01: quarantine is a *plan-level execution fence*, not a display status.
When a scheduler generation loses its lease, every unfinished step is fenced:

  * RUNNING     -> UNCERTAIN (the result may have side effects; never replay)
  * PENDING / BLOCKED_BY_DEPENDENCY
                -> BLOCKED with error_code=PLAN_QUARANTINED_UNSTARTED
                   (it never started, so it can be restored by a human)

The plan stays at RECOVERY_REQUIRED.  ``try_start_step`` refuses to claim any
step of such a plan regardless of the caller's lease epoch, so no new executor
can run quarantined work.  Only ``clear_quarantine`` -- an explicit manual
operation -- lifts the fence and restores the never-started steps.
"""
import time

try:  # imported as engine._orphan_recovery (namespace package)
    from . import plan_store as store
except ImportError:  # imported with engine/ itself on sys.path
    import plan_store as store


_UNSTARTED_STATUSES = ("PENDING", "BLOCKED_BY_DEPENDENCY")


def _unfinished_unstarted(conn, plan_id):
    """Steps that had not started when the quarantine was placed."""
    placeholders = ",".join("?" for _ in _UNSTARTED_STATUSES)
    return [store._row(r) for r in conn.execute(
        "SELECT * FROM plan_steps WHERE plan_id=? AND status IN (%s) ORDER BY seq"
        % placeholders, (plan_id, *_UNSTARTED_STATUSES)).fetchall()]


def quarantine_expired(conn, plan_id, expected_epoch):
    """Fence one dead scheduler generation and quarantine all unfinished work.

    Called by the trusted supervisor after discovery, never by a query or a
    worker.  Expiry only withdraws authority.  It cannot prove process death.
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
        unstarted = _unfinished_unstarted(conn, plan_id)
        if not steps and not unstarted and plan["status"] != "RUNNING":
            conn.rollback()
            return []
        ts = store._now()
        conn.execute(
            """UPDATE plans SET owner_token=NULL, lease_epoch=lease_epoch+1,
               lease_expires_at=0, status=?, updated_at=?
               WHERE plan_id=?""", (store.QUARANTINED_PLAN_STATUS, ts, plan_id))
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
        # R17-C01: a step that never started is parked, not left runnable.
        # error_code is the precise marker clear_quarantine uses to restore
        # only these steps; a genuine BLOCKED step is never touched.
        for step in unstarted:
            conn.execute(
                """UPDATE plan_steps SET status='BLOCKED',
                   verdict='QUARANTINED_UNSTARTED', ended_at=?,
                   error_code=?, error_summary=?,
                   start_token=NULL, attempt_id=NULL, owner_token=NULL,
                   fence_epoch=0, launch_run_id=NULL, launch_phase=NULL,
                   launch_pid=NULL
                   WHERE plan_id=? AND step_id=?
                     AND status IN ('PENDING','BLOCKED_BY_DEPENDENCY')""",
                (ts, store.QUARANTINE_UNSTARTED_ERROR,
                 "Scheduler lease lost before this step started; quarantined "
                 "until manual reconcile", plan_id, step["step_id"]))
            store._event(conn, plan_id, step["step_id"], "STEP_QUARANTINED_UNSTARTED", {
                "by": "supervisor", "reason": "no live lease",
                "previous_status": step["status"],
            }, ts)
        store._event(conn, plan_id, None, "PLAN_STATUS", {
            "status": store.QUARANTINED_PLAN_STATUS, "previous_epoch": expected_epoch,
            "new_epoch": expected_epoch + 1, "orphan_count": len(steps),
            "quarantined_unstarted": [step["step_id"] for step in unstarted],
        }, ts)
        conn.commit()
        return [step["step_id"] for step in steps]
    except BaseException:
        conn.rollback()
        raise


def clear_quarantine(conn, plan_id, *, by, reason):
    """Human reconciliation: lift the fence and restore never-started steps.

    This is the only legal way out of a quarantine.  It refuses while any step
    is still RUNNING or any launch budget is unsettled, so a live worker or an
    unreconciled side effect can never be silently re-admitted.  UNCERTAIN
    steps are not replayed here: they stay UNCERTAIN and their budget is
    settled through the existing ``reconcile_launch_budget`` path.
    """
    if not str(by or "").strip() or not str(reason or "").strip():
        raise store.PlanStateError("quarantine clearance requires by and reason")
    if store.current_fence() is not None:
        raise store.FenceViolation("quarantine clearance is a manual operation")
    conn.execute("BEGIN IMMEDIATE")
    try:
        plan = store.get_plan(conn, plan_id)
        if not plan or plan["status"] != store.QUARANTINED_PLAN_STATUS:
            conn.rollback()
            return []
        if plan["owner_token"] and float(plan["lease_expires_at"] or 0.0) > time.time():
            raise store.PlanStateError("plan is owned by a live scheduler")
        if store.stale_running_steps(conn, plan_id):
            raise store.PlanStateError("RUNNING steps remain; reconcile them before clearing")
        if any(int(row["launches_reserved"]) for row in store.all_steps(conn, plan_id)):
            raise store.PlanStateError(
                "unsettled launch reservation remains; settle budget before clearing")
        ts = store._now()
        rows = conn.execute(
            """SELECT step_id FROM plan_steps WHERE plan_id=?
               AND status='BLOCKED' AND error_code=? ORDER BY seq""",
            (plan_id, store.QUARANTINE_UNSTARTED_ERROR)).fetchall()
        restored = [row["step_id"] for row in rows]
        for sid in restored:
            conn.execute(
                """UPDATE plan_steps SET status='PENDING', verdict=NULL,
                   error_code=NULL, error_summary=NULL, ended_at=NULL,
                   start_token=NULL, attempt_id=NULL, owner_token=NULL,
                   fence_epoch=0, launch_run_id=NULL, launch_phase=NULL,
                   launch_pid=NULL
                   WHERE plan_id=? AND step_id=? AND status='BLOCKED'
                     AND error_code=?""",
                (plan_id, sid, store.QUARANTINE_UNSTARTED_ERROR))
            store._event(conn, plan_id, sid, "STEP_QUARANTINE_CLEARED", {
                "by": by, "reason": reason,
            }, ts)
        conn.execute(
            """UPDATE plans SET status='VALIDATED', owner_token=NULL,
               lease_expires_at=0, updated_at=? WHERE plan_id=?""", (ts, plan_id))
        store._event(conn, plan_id, None, "PLAN_QUARANTINE_CLEARED", {
            "by": by, "reason": reason, "restored_steps": restored,
            "previous_epoch": plan["lease_epoch"],
        }, ts)
        conn.commit()
        return restored
    except BaseException:
        conn.rollback()
        raise
