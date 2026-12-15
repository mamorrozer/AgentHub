"""Adaptive node/attempt bookkeeping on the reused V1.3 plan state.

There is exactly ONE business state store: ``state/plans/plan_state.sqlite3``
produced by the frozen ``plan_store`` module.  This adapter adds no tables and
no statuses.  It only:

* registers an adaptive plan (same contract machinery as the Dispatcher);
* registers *new nodes* into the existing ``plan_steps`` table (the V1.3 public
  API forbids adding steps through ``revise_plan``, so the insertion is fenced
  and audited with ``ADAPTIVE_NODE_REGISTERED`` events);
* claims one attempt per node with the reused CAS claim;
* writes terminal statuses through ``set_step_status`` under the attempt fence.
"""

from __future__ import annotations

import contextlib
import uuid
from pathlib import Path

from . import paths

paths.bootstrap()

import plan_model  # noqa: E402
import plan_store  # noqa: E402

LOCAL = "LOCAL_DETERMINISTIC"
CLI = "CLI_ARTIFACT_WORKER"

TASK_BUILD = "adaptive_build"
TASK_TEST = "adaptive_test"
TASK_REPAIR = "adaptive_repair"
TASK_NEWTEST = "adaptive_new_test"
TASK_VERIFY = "adaptive_verify"
TASK_REGRESSION = "adaptive_regression"
TASK_REVIEW = "adaptive_review"


class StateError(RuntimeError):
    pass


def build_step(step_id: str, seq: int, *, plan_id: str, task_type: str,
               execution_mode: str, objective: str, handler: str | None = None,
               dependencies: list | None = None, max_launches: int = 0,
               timeout_seconds: int = 180, model_profile: str | None = None,
               output_schema: str = "adaptive/v1") -> dict:
    if execution_mode not in (LOCAL, CLI):
        raise StateError("execution_mode must be %s or %s" % (LOCAL, CLI))
    route = "L0" if execution_mode == LOCAL else "L1"
    if execution_mode == LOCAL and max_launches != 0:
        raise StateError("local node must not consume model launches")
    if execution_mode == CLI and max_launches < 1:
        raise StateError("model node needs at least one launch")
    return {
        "step_id": step_id,
        "seq": int(seq),
        "task_id": "%s.%s" % (plan_id, step_id),
        "execution_mode": execution_mode,
        "route_level": route,
        "task_type": task_type,
        "handler": handler,
        "input_files": [],
        "objective": objective,
        "output_schema": output_schema,
        "acceptance_checks": [],
        "dependencies": list(dependencies or []),
        "model_profile": model_profile,
        "budget": {"max_launches": int(max_launches),
                   "timeout_seconds": int(timeout_seconds)},
        "escalation_conditions": [
            "UNCERTAIN 不自动重放，先对账",
            "预算或次数上限到达即停止并输出根因",
        ],
    }


def _md_text(plan_id: str, version: str, objective: str) -> str:
    return (
        "# %s · 自适应修复执行计划\n\n"
        "plan_id: %s\n"
        "plan_version: %s\n\n"
        "## 目标\n\n%s\n\n"
        "## 边界\n\n"
        "- 复用 V1.3 plan_store 状态、调度器与启动预算\n"
        "- 不删除测试、不降低断言质量、不伪造状态\n"
        "- UNKNOWN / UNCERTAIN 先对账，不自动重放\n"
        % (plan_id, plan_id, version, objective)
    )


class PlanStateStore:
    def __init__(self, root: Path, plan_id: str, *, total_launches: int,
                 objective: str, version: str = "1.0.0"):
        self.root = Path(root).resolve()
        self.plan_id = plan_id
        self.total_launches = int(total_launches)
        self.objective = objective
        self.version = version
        self.db_path = self.root / "state" / "plans" / "plan_state.sqlite3"
        self._owner = None
        self._epoch = 0

    # ----------------------------------------------------------- plumbing
    @contextlib.contextmanager
    def connection(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        plan_store.init_plan_db(str(self.db_path))
        conn = plan_store.connect(str(self.db_path))
        try:
            yield conn
        finally:
            conn.close()

    def _spec(self, steps: list) -> plan_model.PlanSpec:
        raw = {
            "plan_id": self.plan_id,
            "plan_version": self.version,
            "objective": self.objective,
            "data_class": "SYNTHETIC_TEXT",
            "acceptance_authority": ["operator"],
            "budget": {
                "total_launches": self.total_launches,
                "per_step_max_launches": 1,
                "max_timeout_seconds": 900,
            },
            "steps": steps,
        }
        md_text = _md_text(self.plan_id, self.version, self.objective)
        return plan_model.PlanSpec(
            path=str(self.root / "state" / "plans" / ("%s.json" % self.plan_id)),
            raw=raw, steps=steps,
            fingerprint=plan_model.plan_fingerprint(raw),
            md_sha256=plan_model.sha256_text(md_text),
            md_semantic_sha256=plan_model.plan_md_semantic_fingerprint(md_text),
            md_text=md_text, base_dir=str(self.root))

    def register(self, steps: list) -> dict:
        """Create the plan (idempotent) and materialise its initial nodes."""
        spec = self._spec(steps)
        with self.connection() as conn:
            plan = plan_store.create_or_get_plan(
                conn, spec, artifact_root=str(self.root / "state" / "adaptive" / self.plan_id))
        return plan

    # -------------------------------------------------------------- lease
    def acquire(self, lease_seconds: int = 120) -> dict:
        owner = "adaptive-%s-%s" % (self.plan_id, uuid.uuid4().hex[:8])
        with self.connection() as conn:
            lease = plan_store.acquire_plan_lease(conn, self.plan_id, owner, lease_seconds)
        self._owner = owner
        self._epoch = int(lease["epoch"])
        return lease

    def renew(self, lease_seconds: int = 120) -> float:
        if not self._owner:
            raise StateError("no lease held")
        with self.connection() as conn:
            return plan_store.renew_plan_lease(
                conn, self.plan_id, self._owner, lease_seconds, epoch=self._epoch)

    def release(self) -> bool:
        if not self._owner:
            return False
        with self.connection() as conn:
            released = plan_store.release_plan_lease(
                conn, self.plan_id, self._owner, epoch=self._epoch)
        self._owner, self._epoch = None, 0
        return released

    @property
    def owner(self):
        return self._owner

    @property
    def epoch(self):
        return self._epoch

    def scheduler_fence(self) -> dict:
        if not self._owner:
            raise StateError("no scheduler lease held")
        return {"owner_token": self._owner, "epoch": self._epoch}

    # --------------------------------------------------------------- reads
    def plan(self) -> dict:
        with self.connection() as conn:
            return plan_store.get_plan(conn, self.plan_id)

    def steps(self) -> list:
        with self.connection() as conn:
            return plan_store.all_steps(conn, self.plan_id)

    def step(self, step_id: str) -> dict | None:
        with self.connection() as conn:
            return plan_store.get_step(conn, self.plan_id, step_id)

    def events(self) -> list:
        with self.connection() as conn:
            return plan_store.events(conn, self.plan_id)

    def budget(self) -> dict:
        with self.connection() as conn:
            return plan_store.budget_report(conn, self.plan_id)

    def budget_invariants(self) -> dict:
        with self.connection() as conn:
            return plan_store.budget_invariants(conn, self.plan_id)

    def status(self, step_id: str) -> str | None:
        row = self.step(step_id)
        return row["status"] if row else None

    def next_seq(self) -> int:
        rows = self.steps()
        return max([int(r["seq"]) for r in rows] or [0]) + 1

    # --------------------------------------------------------- node writes
    def register_node(self, step: dict) -> dict:
        """Insert one new node into the existing plan_steps table, fenced."""
        if not self._owner:
            raise StateError("node registration requires the scheduler lease")
        contract = plan_store.step_contract_json(step)
        fence = self.scheduler_fence()
        with self.connection() as conn:
            plan = plan_store.get_plan(conn, self.plan_id)
            if not plan or plan["owner_token"] != self._owner or int(plan["lease_epoch"]) != self._epoch:
                raise StateError("node registration lost the plan lease")
            import time
            if float(plan["lease_expires_at"]) <= time.time():
                raise StateError("node registration lease expired")
            existing = plan_store.get_step(conn, self.plan_id, step["step_id"])
            if existing is not None:
                raise StateError("node %s already exists" % step["step_id"])
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """INSERT INTO plan_steps (plan_id, step_id, seq, route_level, execution_mode,
                       task_type, contract_json, status, launches_cap, launches_reserved, launches_used)
                       VALUES (?,?,?,?,?,?,?,?,?,0,0)""",
                    (self.plan_id, step["step_id"], int(step["seq"]), step["route_level"],
                     step["execution_mode"], step["task_type"], contract, "PENDING",
                     int(step["budget"]["max_launches"])),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            plan_store.record_event(
                conn, self.plan_id, step["step_id"], "ADAPTIVE_NODE_REGISTERED",
                {"task_type": step["task_type"], "execution_mode": step["execution_mode"],
                 "dependencies": step["dependencies"], "objective": step["objective"],
                 "launches_cap": int(step["budget"]["max_launches"]),
                 "contract_sha256": plan_model.sha256_text(contract),
                 "fence_epoch": self._epoch},
                fence=fence)
        return self.step(step["step_id"])

    # ------------------------------------------------------- attempt writes
    def claim(self, step_id: str) -> tuple[dict, str]:
        """CAS claim: PENDING -> RUNNING under the current lease epoch."""
        fence = self.scheduler_fence()
        attempt_id = "att-" + uuid.uuid4().hex
        with self.connection() as conn:
            row = plan_store.try_start_step(conn, self.plan_id, step_id,
                                            self._owner, epoch=self._epoch,
                                            attempt_id=attempt_id)
        return row, attempt_id

    def bind(self, attempt_id: str):
        return _Fence(attempt_id, self._owner, self._epoch)

    def finish(self, step_id: str, attempt_id: str, status: str, **fields) -> dict:
        with self.connection() as conn:
            plan_store.bind_fence(self._owner, self._epoch, attempt_id)
            try:
                return plan_store.set_step_status(conn, self.plan_id, step_id, status, **fields)
            finally:
                plan_store.clear_fence()

    def block(self, step_id: str, blockers: list) -> bool:
        with self.connection() as conn:
            return plan_store.block_pending_step(
                conn, self.plan_id, step_id, blockers, fence=self.scheduler_fence())

    def recover_orphan(self, step_id: str, *, by: str, reason: str) -> dict:
        """Orphaned RUNNING -> UNCERTAIN; never a replay. Requires no live lease."""
        with self.connection() as conn:
            return plan_store.recover_stale_step(conn, self.plan_id, step_id, by, reason)

    def event(self, step_id: str | None, name: str, detail: dict) -> None:
        with self.connection() as conn:
            plan_store.record_event(conn, self.plan_id, step_id, name, detail,
                                    fence=self.scheduler_fence())

    def set_plan_status(self, status: str, detail: dict | None = None) -> None:
        with self.connection() as conn:
            plan_store.set_plan_status(conn, self.plan_id, status, detail,
                                       fence=self.scheduler_fence())


class _Fence:
    """Context manager binding the worker thread to one attempt."""

    def __init__(self, attempt_id, owner, epoch):
        self.attempt_id = attempt_id
        self.owner = owner
        self.epoch = epoch

    def __enter__(self):
        plan_store.bind_fence(self.owner, self.epoch, self.attempt_id)
        return self.attempt_id

    def __exit__(self, exc_type, exc, tb):
        plan_store.clear_fence()
        return False
