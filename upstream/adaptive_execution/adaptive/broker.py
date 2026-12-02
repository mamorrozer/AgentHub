"""Thin wrapper around the reused launch budget (the real Launch Broker).

The order is fixed and persisted before any process is spawned:

    reserve -> intent -> (spawn) -> confirm(pid) | release(start_prevented)

A start that cannot be proven never consumes budget; a start that did happen
consumes it even when the model output is garbage.  This is the release
semantics, unchanged.
"""

from __future__ import annotations

import plan_store

from .state import PlanStateStore


class BrokerError(RuntimeError):
    pass


class LaunchBroker:
    def __init__(self, store: PlanStateStore, step_id: str, attempt_id: str, run_id: str):
        self.store = store
        self.step_id = step_id
        self.attempt_id = attempt_id
        self.run_id = run_id
        self.plan_id = store.plan_id

    def _fence(self):
        return {"owner_token": self.store.owner, "epoch": self.store.epoch,
                "attempt_id": self.attempt_id}

    def reserve(self) -> dict:
        with self.store.connection() as conn:
            plan_store.bind_fence(self.store.owner, self.store.epoch, self.attempt_id)
            try:
                return plan_store.reserve_launch(
                    conn, self.plan_id, self.step_id, run_id=self.run_id)
            finally:
                plan_store.clear_fence()

    def intent(self) -> None:
        with self.store.connection() as conn:
            plan_store.bind_fence(self.store.owner, self.store.epoch, self.attempt_id)
            try:
                plan_store.record_launch_intent(conn, self.plan_id, self.step_id, self.run_id)
            finally:
                plan_store.clear_fence()

    def authorize(self) -> None:
        with self.store.connection() as conn:
            plan_store.bind_fence(self.store.owner, self.store.epoch, self.attempt_id)
            try:
                plan_store.authorize_process_start(conn, self.plan_id, self.step_id, self.run_id)
            finally:
                plan_store.clear_fence()

    def confirm(self, pid: int, *, source: str = "process_spawn_returncode",
                proof: dict | None = None) -> None:
        with self.store.connection() as conn:
            plan_store.bind_fence(self.store.owner, self.store.epoch, self.attempt_id)
            try:
                plan_store.confirm_launch(conn, self.plan_id, self.step_id,
                                          run_id=self.run_id, pid=pid,
                                          source=source, proof=proof or {})
            finally:
                plan_store.clear_fence()

    def release(self, reason: str, *, start_prevented: bool = True) -> None:
        with self.store.connection() as conn:
            plan_store.bind_fence(self.store.owner, self.store.epoch, self.attempt_id)
            try:
                plan_store.release_launch(conn, self.plan_id, self.step_id, reason,
                                          run_id=self.run_id,
                                          start_prevented=start_prevented)
            finally:
                plan_store.clear_fence()


def reconcile_launch(db_path, plan_id: str, step_id: str, *, attempt_id: str,
                     run_id: str, started: bool, by: str, reason: str,
                     evidence: str, pid: int | None = None) -> dict:
    """Operator-attested settlement of an UNCERTAIN launch (no replay).

    Requires the scheduler lease to be released: the reused store refuses a
    manual reconciliation while a live scheduler still owns the plan.
    """
    plan_store.init_plan_db(str(db_path))
    conn = plan_store.connect(str(db_path))
    try:
        return plan_store.reconcile_launch_budget(
            conn, plan_id, step_id, attempt_id=attempt_id, run_id=run_id,
            started=started, by=by, reason=reason, evidence=evidence, pid=pid)
    finally:
        conn.close()
