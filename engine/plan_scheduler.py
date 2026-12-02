"""Bounded parallel DAG scheduler for the Dispatcher plan executor (v0.2.8).

This module is deliberately small and dependency-free (stdlib only):

  ``ReadyQueue``          dependency counter + deterministic ready order;
  ``BoundedDagExecutor``  dispatches ready steps to a bounded thread pool.

Design rules that the executor can rely on:

  * the DAG is already validated by ``plan_model.validate_plan``;
  * one step is dispatched at most once per scheduler run (the database
    ``try_start_step`` CAS is the final guard, not this queue);
  * a dependent step is only dispatched after every dependency reports a
    SATISFIED status;
  * a dependency failure blocks its whole downstream subtree while unrelated
    branches keep running;
  * the aggregation order is seq order, never completion order;
  * L1 (real CLI) concurrency is closed by default: even with
    ``max_concurrency > 1`` at most one CLI step may be in flight unless the
    caller explicitly enables ``l1_parallel`` *and* the adapter declares that
    capability.  L0 steps are always allowed to overlap.

The executor never writes plan state itself; it receives callbacks implemented
by ``PlanRunner`` so every write stays in one auditable place.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from plan_store import dependency_satisfied

DEFAULT_CONCURRENCY = 1
MAX_CONCURRENCY = 4

SATISFIED = ("COMPLETED", "ACCEPTED", "HUMAN_ACCEPTED")
PERMANENTLY_UNSATISFIED = ("FAILED", "BLOCKED", "UNCERTAIN")
RE_EVALUABLE = ("PENDING", "BLOCKED_BY_DEPENDENCY")


class SchedulerConfigError(ValueError):
    """Invalid concurrency configuration."""


def validate_concurrency(value, *, name="max_concurrency"):
    """Accept only integers 1..4 (bool is not an integer here)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise SchedulerConfigError("%s must be an integer, got %r" % (name, value))
    if value < 1 or value > MAX_CONCURRENCY:
        raise SchedulerConfigError(
            "%s must be between 1 and %d, got %d (bounded parallelism only)"
            % (name, MAX_CONCURRENCY, value)
        )
    return value


class ReadyQueue:
    """Dependency-counted ready queue ordered by the plan's ``seq``.

    The queue is pure in-memory bookkeeping.  Its view is seeded from the
    persisted step statuses and then updated as callbacks report outcomes.
    """

    def __init__(self, spec):
        self.steps = {step["step_id"]: step for step in spec.steps}
        self.children = {sid: [] for sid in self.steps}
        self.dependencies = {}
        for sid, step in self.steps.items():
            deps = list(step.get("dependencies") or [])
            self.dependencies[sid] = deps
            for dep in deps:
                self.children[dep].append(sid)
        self.remaining = {sid: len(self.dependencies[sid]) for sid in self.steps}
        self.state = {sid: "OPEN" for sid in self.steps}

    def seed(self, statuses):
        """Seed from persisted statuses; returns {sid: status} for terminal rows."""
        satisfied = [sid for sid, status in statuses.items() if status in SATISFIED or status == "COMPLETED_REVIEW_REQUIRED"]
        for sid in satisfied:
            self.state[sid] = "SATISFIED"
        for sid in satisfied:
            for child in self.children[sid]:
                if dependency_satisfied(self.steps[child], sid, statuses[sid]):
                    self.remaining[child] -= 1
        terminal_unsatisfied = [sid for sid, status in statuses.items()
                                if status in PERMANENTLY_UNSATISFIED]
        for sid in terminal_unsatisfied:
            self.state[sid] = "UNSAT"
        return {"satisfied": satisfied, "unsatisfied": terminal_unsatisfied}

    def ready(self):
        """Ready step ids in deterministic seq order (not yet dispatched)."""
        return sorted(
            (sid for sid in self.steps
             if self.state[sid] == "OPEN" and self.remaining[sid] == 0),
            key=lambda sid: self.steps[sid]["seq"],
        )

    def dispatch(self, sid):
        self.state[sid] = "DISPATCHED"

    def satisfy(self, sid, status="COMPLETED"):
        if self.state[sid] == "SATISFIED":
            return []
        self.state[sid] = "SATISFIED"
        newly_ready = []
        for child in self.children[sid]:
            if self.state[child] != "OPEN":
                continue
            if not dependency_satisfied(self.steps[child], sid, status):
                continue
            self.remaining[child] -= 1
            if self.remaining[child] == 0:
                newly_ready.append(child)
        return sorted(newly_ready, key=lambda item: self.steps[item]["seq"])

    def fail(self, sid):
        self.state[sid] = "UNSAT"

    def mark_unsat(self, sid):
        """A descendant blocked by an upstream failure."""
        self.state[sid] = "UNSAT"

    def open_steps(self):
        return sorted((sid for sid in self.steps if self.state[sid] == "OPEN"),
                      key=lambda sid: self.steps[sid]["seq"])

    def descendants(self, sid):
        """All transitive children of ``sid`` (never includes ``sid``)."""
        out, stack = [], list(self.children[sid])
        while stack:
            current = stack.pop()
            if current in out:
                continue
            out.append(current)
            stack.extend(self.children[current])
        return sorted(out, key=lambda item: self.steps[item]["seq"])


class BoundedDagExecutor:
    """Dispatch ready DAG steps into a bounded worker pool."""

    def __init__(self, spec, *, max_concurrency=DEFAULT_CONCURRENCY,
                 l1_parallel=False, read_status, run_step, mark_blocked,
                 on_skip=None, on_no_retry=None, heartbeat=None):
        self.spec = spec
        self.steps = {step["step_id"]: step for step in spec.steps}
        self.max_concurrency = validate_concurrency(max_concurrency)
        self.l1_parallel = bool(l1_parallel)
        self._read_status = read_status
        self._run_step = run_step
        self._mark_blocked = mark_blocked
        self._on_skip = on_skip or (lambda sid, status: None)
        self._on_no_retry = on_no_retry or (lambda sid, status: None)
        self._heartbeat = heartbeat
        self._heartbeat_interval = None
        self._lock = threading.Lock()
        self._in_flight = 0
        self._peak_in_flight = 0
        self._cli_in_flight = 0
        self._worker_error = None
        self.lease_lost = False

    def set_heartbeat_interval(self, seconds):
        self._heartbeat_interval = float(seconds)

    # -------------------------------------------------------------- helpers
    def _is_cli(self, sid):
        return self.steps[sid]["execution_mode"] == "CLI_ARTIFACT_WORKER"

    def _enter(self):
        with self._lock:
            self._in_flight += 1
            self._peak_in_flight = max(self._peak_in_flight, self._in_flight)

    def _leave(self):
        with self._lock:
            self._in_flight -= 1

    def _cli_allowed(self, sid):
        """L1 parallel interface: closed unless explicitly enabled."""
        if not self._is_cli(sid):
            return True
        with self._lock:
            if self.l1_parallel:
                return self._cli_in_flight < self.max_concurrency
            return self._cli_in_flight < 1

    def _take_cli_slot(self):
        with self._lock:
            self._cli_in_flight += 1

    def _drop_cli_slot(self):
        with self._lock:
            self._cli_in_flight -= 1

    # ----------------------------------------------------------------- run
    def run(self):
        """Run the DAG; returns execution statistics for the report."""
        started = time.monotonic()
        statuses = {sid: self._read_status(sid) for sid in self.steps}
        queue = ReadyQueue(self.spec)
        seeded = queue.seed(statuses)
        for sid in seeded["satisfied"]:
            self._on_skip(sid, statuses[sid])
        for sid in seeded["unsatisfied"]:
            self._on_no_retry(sid, statuses[sid])

        # Existing failures block their downstream before any new dispatch.
        for sid in seeded["unsatisfied"]:
            self._block_downstream(queue, sid)

        futures = {}
        executed = 0

        def beat():
            if self._heartbeat is None or self.lease_lost:
                return True
            try:
                self._heartbeat()
                return True
            except Exception:
                self.lease_lost = True
                return False

        with ThreadPoolExecutor(max_workers=self.max_concurrency,
                                thread_name_prefix="ah-plan") as pool:
            while True:
                # Lease heartbeat: keeps a *live* scheduler's ownership even
                # when one step runs longer than the lease.  A stolen/expired
                # lease stops new dispatches, so two schedulers never overlap.
                beat()
                # ------------------------------------------------- dispatch
                if not self.lease_lost:
                    while len(futures) < self.max_concurrency:
                        ready = queue.ready()
                        picked = None
                        for sid in ready:
                            if self._cli_allowed(sid):
                                picked = sid
                                break
                        if picked is None:
                            break
                        queue.dispatch(picked)
                        is_cli = self._is_cli(picked)
                        if is_cli:
                            self._take_cli_slot()
                        self._enter()
                        future = pool.submit(self._run_one, picked, is_cli)
                        futures[future] = (picked, is_cli)
                if not futures:
                    break
                # ---------------------------------------------------- wait
                done, _pending = wait(
                    futures, timeout=self._heartbeat_interval,
                    return_when=FIRST_COMPLETED)
                if not done:
                    continue
                for future in done:
                    sid, is_cli = futures.pop(future)
                    if is_cli:
                        self._drop_cli_slot()
                    self._leave()
                    try:
                        status = future.result()
                    except Exception as exc:  # worker must already persist FAILED
                        status = "FAILED"
                        self._worker_error = str(exc)
                    executed += 1
                    if status == "FENCE_LOST":
                        # A worker discovered that its lease epoch/attempt was
                        # superseded.  Stop dispatching; never let this old
                        # scheduler overwrite the new owner's state.
                        self.lease_lost = True
                        queue.fail(sid)
                        continue
                    if status in SATISFIED or status == "COMPLETED_REVIEW_REQUIRED":
                        queue.satisfy(sid, status)
                    else:
                        queue.fail(sid)
                        self._block_downstream(queue, sid)
                # A blocked branch can release nothing, but the loop keeps
                # draining other branches until every step is terminal.
        duration = time.monotonic() - started
        leftover = queue.open_steps()
        return {
            "max_concurrency": self.max_concurrency,
            "l1_parallel": self.l1_parallel,
            "lease_lost": self.lease_lost,
            "peak_in_flight": self._peak_in_flight,
            "steps_executed": executed,
            "steps_skipped_already_completed": len(seeded["satisfied"]),
            "steps_blocked_by_dependency": sum(
                1 for sid in self.steps
                if self._read_status(sid) == "BLOCKED_BY_DEPENDENCY"),
            "leftover_open_steps": leftover,
            "duration_seconds": round(duration, 3),
            "deterministic_order": "seq",
        }

    def _run_one(self, sid, is_cli):
        return self._run_step(self.steps[sid])

    def _block_downstream(self, queue, failed_sid):
        """Mark the whole downstream subtree BLOCKED_BY_DEPENDENCY.

        Unrelated branches are untouched.  Traversal stops at a step that is
        already SATISFIED: a previously completed node cuts the dependency
        path, so its own descendants do not inherit this failure.  A step is
        only rewritten when it is still PENDING / BLOCKED_BY_DEPENDENCY;
        completed or running rows are never overwritten.
        """
        seen = {failed_sid}
        stack = [failed_sid]
        while stack:
            current = stack.pop()
            for child in queue.children[current]:
                if child in seen:
                    continue
                seen.add(child)
                if queue.state[child] == "SATISFIED":
                    continue
                if queue.state[child] == "OPEN":
                    blockers = []
                    for dep in queue.dependencies[child]:
                        dep_status = self._read_status(dep)
                        if not dependency_satisfied(self.steps[child], dep, dep_status):
                            blockers.append("%s=%s" % (dep, dep_status))
                    blockers = blockers or ["%s=UNSATISFIED_ANCESTOR" % current]
                    if self._mark_blocked(child, blockers):
                        queue.mark_unsat(child)
                stack.append(child)
