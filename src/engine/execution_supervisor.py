"""Opt-in Windows TEST_ONLY service, one slot per process. See R17_B06."""
import argparse
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import uuid

if __name__ == "__main__":
    sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]

import plan_store as store
from _orphan_recovery import quarantine_expired
from _fixture_job import observe
import launch_port as ports

STEP = "fixture"
ADMIT = "B06_TEST_ADMITTED"
CANCEL = "B06_CANCEL_REQUESTED"
PERMIT = "B06_GATE_CONSUMED"
PREPARED = "LAUNCH_PREPARED"
PORT_REFUSED = "LAUNCH_START_REFUSED"
ASYNC_ADMIT = "ASYNC_ADMITTED"
ASYNC_CANCEL = "ASYNC_CANCEL_REQUESTED"
ASYNC_PERMIT = "ASYNC_GATE_CONSUMED"
ASYNC_UNIT_TERMINAL = "ASYNC_UNIT_TERMINAL"
ASYNC_UNIT_RESULT = "ASYNC_UNIT_RESULT"


@contextmanager
def locked(c):
    if store.current_fence() is not None:
        raise store.FenceViolation("host operation only")
    with c:
        c.execute("BEGIN IMMEDIATE")
        yield


class LockedPort:
    """Serialize Host Broker calls while independent units run in threads.

    SQLite ledgers are opened per thread (``check_same_thread`` remains
    enforced).  One BrokerPort is shared because the local Broker owns one
    service identity/key catalogue; only its short prepare/start/poll/cancel
    calls need serialization, not the child processes themselves.
    """

    def __init__(self, port):
        self._port = port
        self._lock = threading.Lock()

    def __getattr__(self, name):
        return getattr(self._port, name)

    def prepare(self, *args, **kwargs):
        with self._lock:
            return self._port.prepare(*args, **kwargs)

    def start(self, *args, **kwargs):
        with self._lock:
            return self._port.start(*args, **kwargs)

    def poll(self, *args, **kwargs):
        with self._lock:
            return self._port.poll(*args, **kwargs)

    def cancel(self, *args, **kwargs):
        with self._lock:
            return self._port.cancel(*args, **kwargs)

    def close(self, *args, **kwargs):
        with self._lock:
            return self._port.close(*args, **kwargs)


def event(c, key, name):
    row = c.execute("SELECT detail FROM plan_events WHERE plan_id=? AND event=? ORDER BY id DESC LIMIT 1",
                    (key, name)).fetchone()
    return json.loads(row[0]) if row else None


def spec_for(request, delay_ms, timeout_ms, mode):
    if (not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request)
            or type(delay_ms) is not int or not 0 <= delay_ms <= 30000
            or type(timeout_ms) is not int or not 1 <= timeout_ms <= 30000
            or mode not in ("ok", "fail", "tree")):
        raise ValueError("invalid fixture")
    key = "b06-" + request
    inputs = dict(request=request, delay_ms=delay_ms, timeout_ms=timeout_ms, mode=mode)
    digest = sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    budget = dict(total_launches=1)
    return SimpleNamespace(plan_id=key, version="1", fingerprint=digest, md_sha256=digest,
                           md_semantic_sha256=digest, raw=dict(budget=budget, objective=inputs),
                           budget=budget, steps=[dict(step_id=STEP, seq=0, task_id=key,
                           route_level="L0", execution_mode="LOCAL_DETERMINISTIC",
                           task_type="fixture", budget=dict(max_launches=1))])


def submit(c, request, delay_ms=500, timeout_ms=5000, mode="ok"):
    spec = spec_for(request, delay_ms, timeout_ms, mode)
    key = spec.plan_id
    with locked(c):
        prior = event(c, key, ADMIT)
        if not prior and store.get_plan(c, key):
            raise ValueError("foreign plan")
        store._register_plan_locked(c, spec, None)
        if not prior:
            store._event(c, key, STEP, ADMIT, spec.raw["objective"])
    return key


def cancel(c, key):
    with locked(c):
        if not event(c, key, ADMIT):
            raise KeyError(key)
        step = store.get_step(c, key, STEP)
        if step["status"] in ("PENDING", "RUNNING") and not event(c, key, CANCEL):
            store._event(c, key, STEP, CANCEL, dict(attempt_id=step["attempt_id"]))
    return status(c, key)


def status(c, key, port=None):
    with c:
        c.execute("BEGIN")
        if not event(c, key, ADMIT):
            raise KeyError(key)
        plan = store.get_plan(c, key)
        step = store.get_step(c, key, STEP)
        gate = event(c, key, PERMIT)
        cancelled = bool(event(c, key, CANCEL))
        terminal = event(c, key, "B06_TERMINAL")
        prepared = event(c, key, PREPARED)
        refused = event(c, key, PORT_REFUSED)
        confirmed = c.execute(
            """SELECT detail FROM plan_events WHERE plan_id=? AND event='LAUNCH_CONFIRMED'
               ORDER BY id DESC LIMIT 1""", (key,)).fetchone()
    state = terminal["status"] if terminal else step["status"]
    if state == "RUNNING" and plan["lease_expires_at"] <= time.time():
        state = "UNCERTAIN"
    proof = json.loads(confirmed[0]) if confirmed else None
    launch_id = ((prepared or {}).get("launch_id")
                 or ((proof or {}).get("proof") or {}).get("launch_id"))
    host = None
    if port is not None and launch_id:
        # Read-only host view: the operator needs it to settle an UNCERTAIN
        # launch, and it must never be produced by guessing from a dead PID.
        try:
            host = port.host_state(launch_id)
        except ports.PortError as exc:
            host = dict(launch_id=launch_id, state="UNREADABLE", reason_code=exc.code)
    return dict(plan_id=key, status=state, epoch=plan["lease_epoch"],
                expires=plan["lease_expires_at"], attempt_id=step["attempt_id"],
                run_id=step["launch_run_id"], phase=step["launch_phase"],
                cancel_requested=cancelled, used=plan["launches_used"],
                reserved=plan["launches_reserved"], root_process=observe(gate),
                gate=gate, terminal=terminal, prepared=prepared, refused=refused,
                confirmation=(proof or {}).get("proof"), launch_id=launch_id,
                outcome_fact_sha256=(terminal or {}).get("outcome_fact_sha256"),
                uncertain=bool((terminal or {}).get("uncertain")) or state == "UNCERTAIN",
                host=host, test_only=True, model_requests=0)


def finish_step(c, key, step_id, terminal_event, fence, outcome,
                unresolved=False, plan_status=None, **proof):
    with locked(c):
        _, step = store._assert_step_fence(c, key, step_id, fence)
        if step["launches_reserved"] and not unresolved:
            raise store.PlanStateError("unresolved launch")
        if unresolved and step["launches_reserved"] != 1:
            # Only an explicitly unsettled launch may keep its reservation.
            raise store.PlanStateError("no reservation to leave unresolved")
        # Engine's step vocabulary lacks CANCELLED/TIMEOUT/UNKNOWN. Preserve the
        # reason and the full outcome atomically in the same plan, including
        # late cancels, instead of widening the shared step state machine.
        state = outcome if outcome in ("COMPLETED", "FAILED") else "FAILED"
        detail = dict(status=outcome, attempt_id=fence["attempt_id"],
                      run_id=step["launch_run_id"], **proof)
        fields = dict(run_id=step["launch_run_id"],
                      error_code=None if state == "COMPLETED" else outcome)
        if outcome == "UNKNOWN":
            # An unproven process outcome must never look like a clean failure.
            store._update_step(c, key, step_id, "UNCERTAIN",
                               dict(fields, verdict="UNCERTAIN"))
        else:
            store._update_step(c, key, step_id, state, fields)
        plan_state = state if plan_status is None else plan_status
        c.execute("UPDATE plans SET status=?, updated_at=? WHERE plan_id=?",
                  (plan_state, store._now(), key))
        if terminal_event:
            store._event(c, key, step_id, terminal_event, detail)
        store._event(c, key, None, "PLAN_STATUS", dict(status=plan_state))


def finish(c, key, fence, outcome, unresolved=False, **proof):
    finish_step(c, key, STEP, "B06_TERMINAL", fence, outcome,
                unresolved=unresolved, **proof)


def consume_step(c, key, step_id, permit_event, cancel_event, fence, run, prepared):
    with locked(c):
        _, row = store._assert_step_fence(c, key, step_id, fence)
        used = c.execute(
            "SELECT 1 FROM plan_events WHERE plan_id=? AND step_id=? AND event=?",
            (key, step_id, permit_event)).fetchone()
        if (row["launch_run_id"] != run or row["launch_phase"] != "INTENT"
                or row["launches_reserved"] != 1 or used):
            raise store.FenceViolation("no unused permit")
        if cancel_event and event(c, key, cancel_event):
            return False
        store._event(c, key, step_id, permit_event, dict(**prepared.identity, run_id=run,
                     epoch=fence["epoch"], attempt_id=fence["attempt_id"],
                     launch_id=prepared.launch_id, tier=prepared.tier,
                     port=prepared.port_name))
    return True


def consume(c, key, fence, run, prepared):
    return consume_step(c, key, STEP, PERMIT, CANCEL, fence, run, prepared)


def execute_step(c, key, owner, inputs, lease, checkpoint, port, *,
                 step_id=STEP, cancel_event=CANCEL, permit_event=PERMIT,
                 terminal_event="B06_TERMINAL", settle=None, finalize=None,
                 plan_status=None, on_reserved=None, start_unit=None):
    attempt, run = uuid.uuid4().hex, uuid.uuid4().hex
    f = dict(owner, attempt_id=attempt)
    store.try_start_step(c, key, step_id, **f)
    store.set_plan_status(c, key, "RUNNING", fence=owner)
    if cancel_event and event(c, key, cancel_event):
        finish_step(c, key, step_id, terminal_event, f, "CANCELLED",
                    prevented=True, plan_status=plan_status)
        if finalize:
            finalize()
        return
    scope = ports.LaunchScope(key, step_id, run, attempt, owner["epoch"])
    try:
        store.reserve_launch(c, key, step_id, f, run_id=run)
    except store.PlanBudgetExhausted:
        # A parallel sibling may have consumed the last launch between the
        # scheduler's precheck and this reservation.  No process exists, so the
        # attempt ends as BLOCKED without a launch or a replay.
        _mark_unit_not_started(c, key, step_id, "BLOCKED",
                               "PLAN_BUDGET_EXHAUSTED")
        return
    store.record_launch_intent(c, key, step_id, run, f)
    if on_reserved is not None:
        on_reserved()
    checkpoint("intent")
    # The process exists now but cannot run yet: it waits behind an owner-bound
    # kill-on-close job (fixture gate) or a suspended thread (host broker).
    try:
        prepared = port.prepare(scope, dict(inputs))
    except ports.PortError as exc:
        if not getattr(exc, "no_process_created", False):
            # The port cannot prove that nothing was created, so the reservation
            # stays unresolved and lease expiry + quarantine handle it.
            raise
        store.release_launch(c, key, step_id, exc.code, f, run_id=run,
                             start_prevented=True)
        finish_step(c, key, step_id, terminal_event, f, "FAILED", prevented=True,
                    tree_empty=True, reason_code=exc.code, port=port.name,
                    tier=port.evidence_tier, plan_status=plan_status)
        if finalize:
            finalize()
        return
    try:
        # Persist the measured identity before anything may cross the start
        # gate, so a crash here leaves a reconcilable record and not a guess.
        with locked(c):
            store._assert_step_fence(c, key, step_id, f)
            store._event(c, key, step_id, PREPARED, dict(
                run_id=run, attempt_id=attempt, port=port.name,
                **prepared.record()))
        allowed = consume_step(c, key, step_id, permit_event, cancel_event, f, run,
                               prepared)
        started = None
        if allowed:
            checkpoint("permit")
            # Serialize the bounded local start with cancellation and takeover.
            # Port implementations must keep start() local: no remote RPC may
            # ever run while the plan ledger write lock is held.
            with locked(c):
                store._assert_step_fence(c, key, step_id, f)
                allowed = not (cancel_event and event(c, key, cancel_event))
                if allowed:
                    # A host that owns the timeout only needs a watchdog past it;
                    # its own poll decides and journals TIMEOUT.
                    requested = inputs["timeout_ms"] / 1000
                    if port.enforces_timeout:
                        deadline = time.monotonic() + max(1.0, requested) + 3.0
                    else:
                        deadline = time.monotonic() + requested
                    if start_unit is None:
                        started = port.start(prepared)
                    else:
                        started = start_unit(
                            port, prepared, scope,
                            lambda: store._assert_step_fence(c, key, step_id, f))
                        allowed = started is not None
        if not allowed:
            port.close(prepared)
            store.release_launch(c, key, step_id, "gate closed", f, run_id=run,
                                 start_prevented=True)
            denied = start_unit is not None and not event(c, key, cancel_event)
            finish_step(c, key, step_id, terminal_event, f, "BLOCKED" if denied else "CANCELLED",
                        reason_code="AUTHORITY_RECHECK_DENIED" if denied else "CANCELLED",
                        prevented=True, tree_empty=True, plan_status=plan_status)
            if finalize:
                finalize()
            return
        if started.get("state") != "RUNNING" or started.get("verified") is False:
            # The start may have happened but its evidence does not hold, so the
            # tree is destroyed and the launch stays unproven.  Budget is not
            # returned: a process may have run.
            stopped = port.cancel(prepared, "UNVERIFIED_LAUNCH")
            port.close(prepared)
            with locked(c):
                store._assert_step_fence(c, key, step_id, f)
                store._event(c, key, step_id, PORT_REFUSED, dict(
                    run_id=run, attempt_id=attempt, launch_id=prepared.launch_id,
                    reason_code=started.get("reason_code") or "START_NOT_RUNNING",
                    state=started.get("state"), fact_sha256=started.get("fact_sha256"),
                    tree_empty=stopped.get("tree_empty"), exit_code=stopped.get("exit_code")))
            finish_step(c, key, step_id, terminal_event, f, "UNKNOWN",
                        exit_code=stopped.get("exit_code"),
                        tree_empty=stopped.get("tree_empty"), uncertain=True,
                        unresolved=True, launch_id=prepared.launch_id,
                        tier=port.evidence_tier,
                        reason_code=started.get("reason_code") or "START_NOT_RUNNING",
                        plan_status=plan_status)
            if finalize:
                finalize()
            return
        checkpoint("sent")
        store.confirm_launch(c, key, step_id, f, run_id=run, pid=prepared.pid,
                             source=prepared.source,
                             proof=dict(launch_id=prepared.launch_id,
                                        fact_sha256=started.get("fact_sha256"),
                                        verified=started.get("verified"),
                                        tier=port.evidence_tier, port=port.name,
                                        request_sha256=prepared.request_sha256))
        heartbeat = 0
        outcome, result, reason_code = "UNKNOWN", {}, None
        while True:
            now = time.monotonic()
            if now >= heartbeat:
                store.renew_plan_lease(c, key, **owner, lease_seconds=lease)
                heartbeat = now + lease / 4
            state = port.poll(prepared)
            kind = state.get("state")
            if kind in ("SUCCEEDED", "EXITED"):
                outcome = "COMPLETED" if state.get("exit_code") == 0 else "FAILED"
                result = state
                break
            if kind == "FAILED":
                outcome, result = "FAILED", state
                break
            if kind in ("CANCELLED", "TIMEOUT"):
                outcome, result = kind, state
                break
            if kind in ("UNKNOWN", "NOT_STARTED", "PREPARED"):
                outcome, result = "UNKNOWN", state
                break
            if (state.get("active_processes") or 0) >= 2:
                checkpoint("tree")
            cancelled = bool(cancel_event and event(c, key, cancel_event))
            if cancelled or now >= deadline:
                if cancelled:
                    reason = "CANCELLED"
                else:
                    reason = "TIMEOUT"
                result = port.cancel(prepared, reason)
                if reason == "CANCELLED":
                    outcome = "CANCELLED" if result.get("tree_empty") is True else "UNKNOWN"
                elif port.enforces_timeout:
                    # The host owns the timeout and has not journalled one.
                    outcome, reason_code = "UNKNOWN", "HOST_TIMEOUT_NOT_CONFIRMED"
                else:
                    outcome = "TIMEOUT" if result.get("tree_empty") is True else "UNKNOWN"
                break
            time.sleep(min(.04, lease / 10))
        proof = dict(exit_code=result.get("exit_code"),
                     tree_empty=result.get("tree_empty"),
                     launch_id=prepared.launch_id,
                     outcome_fact_sha256=result.get("fact_sha256"),
                     fact_verified=result.get("verified"),
                     tier=port.evidence_tier, port=port.name,
                     uncertain=outcome == "UNKNOWN",
                     reason_code=reason_code or result.get("reason_code"))
        if settle is not None:
            settled_outcome, extra = settle(outcome, result, prepared, run)
            outcome = settled_outcome
            proof.update(extra or {})
            proof["uncertain"] = outcome == "UNKNOWN"
        finish_step(c, key, step_id, terminal_event, f, outcome,
                    plan_status=plan_status, **proof)
        if finalize:
            finalize()
    finally:
        port.close(prepared)


def execute(c, key, owner, inputs, lease, checkpoint, port):
    return execute_step(c, key, owner, inputs, lease, checkpoint, port)


def sweep(c, lease=3, checkpoint=lambda phase: None, port=None):
    """Recover expired generations first, then run at most one pending plan."""
    port = port or ports.fixture_port()
    rows = c.execute("""SELECT p.plan_id, p.lease_epoch, s.status FROM plans p
        JOIN plan_steps s ON p.plan_id=s.plan_id JOIN plan_events e ON p.plan_id=e.plan_id
        WHERE e.event=? AND s.step_id=? AND s.status IN ('PENDING','RUNNING')
        AND (p.owner_token IS NULL OR p.lease_expires_at<=?) ORDER BY e.id""",
        (ADMIT, STEP, time.time())).fetchall()
    for key, epoch, state in rows:
        if state == "RUNNING":
            quarantine_expired(c, key, epoch)
    for key, epoch, state in rows:
        if state != "PENDING":
            continue
        token = uuid.uuid4().hex
        try:
            claim = store.acquire_plan_lease(c, key, token, lease)
        except store.PlanLeaseConflict:
            continue
        owner = dict(owner_token=token, epoch=claim["epoch"])
        try:
            # A stale scan can arrive after another slot finished or died.
            step = store.get_step(c, key, STEP)
            inputs = event(c, key, ADMIT)
            spec = spec_for(**inputs)
            plan = store.get_plan(c, key)
            if (step["status"] != "PENDING" or step["attempt_count"]
                    or plan["status"] != "VALIDATED" or event(c, key, PERMIT)
                    or spec.plan_id != key or plan["plan_sha256"] != spec.fingerprint
                    or plan["contract_json"] != store.plan_contract_json(spec)):
                continue
            checkpoint("claimed")
            execute(c, key, owner, inputs, lease, checkpoint, port)
            return True
        finally:
            store.release_plan_lease(c, key, **owner)
    return False


def step_event(c, key, step_id, name):
    row = c.execute(
        "SELECT detail FROM plan_events WHERE plan_id=? AND step_id=? AND event=? "
        "ORDER BY id DESC LIMIT 1", (key, step_id, name)).fetchone()
    return json.loads(row[0]) if row else None


def async_admission(c, key):
    return event(c, key, ASYNC_ADMIT)


def _unit_result_payload(detail):
    payload = {field: detail.get(field) for field in (
        "status", "run_id", "launch_id", "reason_code", "exit_code",
        "tree_empty", "process_exited", "active_processes", "artifacts",
        "artifact_errors", "output_dir", "fact_sha256", "tier", "port", "orchestration")}
    if detail.get("status") in (None, "UNKNOWN"):
        payload["status"] = "UNCERTAIN"
    return payload


def _record_unit_result(c, key, unit_id, detail):
    payload = _unit_result_payload(detail)
    store._event(c, key, unit_id, ASYNC_UNIT_RESULT, payload)
    return payload


def _recover_wave(c, key, owner, admission, root):
    """Rebuild only a missing projection from the committed supervisor proof.

    No reservation or permit is recreated. Require the same attempt, verified
    outcome, published bytes and launch accounting before scheduling new work.
    """
    import async_execution
    from agenthub_orchestration.async_jobs import digest

    with locked(c):
        plan = store._assert_scheduler_fence(c, key, dict(owner, attempt_id=None))
        if plan["plan_sha256"] != digest(admission):
            return False
        steps = store.all_steps(c, key)
        if {step["step_id"] for step in steps} != {u["unit_id"] for u in admission["units"]}:
            return False
        if plan["launches_reserved"] or any(
                step["launches_reserved"] or step["status"] in ("RUNNING", "UNCERTAIN")
                for step in steps):
            return False
        completed = []
        restored = []
        missing = []
        if plan["launches_used"] != sum(step["launches_used"] for step in steps):
            return False
        for step in steps:
            uid = step["step_id"]
            if step["status"] != "COMPLETED":
                if step["status"] == "FAILED" or step["launch_phase"] or step["launches_used"]:
                    return False
                continue
            proof = step_event(c, key, uid, ASYNC_UNIT_TERMINAL)
            permit = step_event(c, key, uid, ASYNC_PERMIT)
            if not proof or not permit:
                return False
            identity = proof["orchestration"]["identity"]
            if (step["launch_phase"] != "CONFIRMED" or step["launches_used"] != 1
                    or proof["status"] != "COMPLETED" or proof["exit_code"] != 0
                    or proof["tree_empty"] is not True or proof["fact_verified"] is not True
                    or not proof["fact_sha256"] or proof["fact_sha256"] != proof["outcome_fact_sha256"]
                    or not proof["launch_id"] or proof["launch_id"] != permit["launch_id"]
                    or identity["task_id"] != admission["job_id"] or identity["step_id"] != uid
                    or identity["plan_id"] != key or step["launch_run_id"] != step["run_id"]
                    or any(not step[k] or step[k] != proof[k] or step[k] != permit[k]
                           or step[k] != identity[k] for k in ("run_id", "attempt_id"))):
                return False
            projected = step_event(c, key, uid, ASYNC_UNIT_RESULT)
            if projected is None:
                missing.append((uid, proof))
                restored.append(uid)
            elif projected != _unit_result_payload(proof):
                return False
            completed.append(uid)
        if completed:
            # Wait until all existing projections agree. A hash failure raises
            # and rolls the reconstructed events back with the same transaction.
            for uid, proof in missing:
                _record_unit_result(c, key, uid, proof)
            async_execution.dependency_manifest(c, root, admission, {"depends_on": completed})
            store._event(c, key, None, "ASYNC_WAVE_RESUMED",
                         dict(epoch=owner["epoch"], verified=completed, restored=restored,
                              launches_used=plan["launches_used"], deadline_at=admission["deadline_at"]))
        return True


def _mark_unit_not_started(c, key, unit_id, status, code):
    store._update_step(c, key, unit_id, "FAILED",
                       dict(error_code=code, verdict=status))
    store._event(c, key, unit_id, ASYNC_UNIT_RESULT,
                 dict(status=status, reason_code=code, tree_empty=True,
                      process_exited=True, active_processes=0, artifacts=[]))


def execute_async_plan(c, key, owner, admission, root, lease, checkpoint,
                       port, n02_store, cfg):
    """Run independent ready units concurrently, dependencies in waves."""
    import async_execution

    units = admission["units"]
    by_id = {unit["unit_id"]: unit for unit in units}
    deadline_at = float(admission["deadline_at"])
    ordered, temporary, permanent = [], set(), set()

    def visit(unit):
        unit_id = unit["unit_id"]
        if unit_id in permanent:
            return
        if unit_id in temporary:
            raise ValueError("async unit dependency cycle at %s" % unit_id)
        temporary.add(unit_id)
        for dep in unit.get("depends_on") or []:
            if dep in by_id:
                visit(by_id[dep])
        temporary.remove(unit_id)
        permanent.add(unit_id)
        ordered.append(unit)

    for unit in units:
        visit(unit)

    database = c.execute("PRAGMA database_list").fetchone()
    plan_path = database[2] if database and database[2] else ""
    shared_port = LockedPort(port) if not isinstance(port, LockedPort) else port

    def run_unit(unit, reserved=None):
        unit_id = unit["unit_id"]
        conn = store.connect(plan_path) if plan_path else c
        try:
            step = store.get_step(conn, key, unit_id)
            if step["status"] in ("COMPLETED", "FAILED", "UNCERTAIN",
                                  "BLOCKED", "CANCELLED"):
                return
            deps = unit.get("depends_on") or []
            if any(store.get_step(conn, key, dep)["status"] != "COMPLETED"
                   for dep in deps):
                _mark_unit_not_started(conn, key, unit_id, "SKIPPED",
                                       "DEPENDENCY_NOT_COMPLETED")
                return
            if event(conn, key, ASYNC_CANCEL):
                _mark_unit_not_started(conn, key, unit_id, "CANCELLED",
                                       "CANCEL_REQUESTED")
                return
            remaining = deadline_at - time.time()
            if remaining <= 0:
                _mark_unit_not_started(conn, key, unit_id, "TIMEOUT",
                                       "JOB_DEADLINE_EXCEEDED")
                return
            timeout_ms = min(int(unit["timeout_seconds"]) * 1000,
                             max(1000, int(remaining * 1000)))
            try:
                dependencies = async_execution.dependency_manifest(conn, root, admission, unit)
            except (OSError, KeyError, TypeError, ValueError):
                _mark_unit_not_started(conn, key, unit_id, "BLOCKED", "DEPENDENCY_EVIDENCE_INVALID")
                return
            spec = dict(job_id=admission["job_id"], unit=unit, dependencies=dependencies,
                        timeout_ms=timeout_ms,
                        sleep_ms=admission.get("sleep_ms") or 0)
            if unit["runner_mode"] == "host_team":
                from agenthub_orchestration import engineering_team
                try:
                    spec["team_script"] = str(engineering_team.live(cfg, admission).role(unit).script)
                except (ValueError, OSError):
                    _mark_unit_not_started(conn, key, unit_id, "BLOCKED", "TEAM_CHANGED")
                    return
            evidence = {"dependencies": dependencies}
            inputs = dict(schema="agenthub.async-unit-spec/1", **spec)
            execute_step(
                conn, key, owner, inputs, lease, checkpoint, shared_port,
                step_id=unit_id, cancel_event=ASYNC_CANCEL,
                permit_event=ASYNC_PERMIT,
                terminal_event=ASYNC_UNIT_TERMINAL,
                start_unit=lambda port, prepared, scope, check_fence: async_execution.start_unit(
                    port, prepared, scope, cfg, admission, unit, evidence, check_fence),
                plan_status="RUNNING",
                on_reserved=(reserved.set if reserved is not None else None),
                settle=lambda outcome, result, prepared, run, unit=unit:
                async_execution.settle(
                    outcome, result, prepared, run, root=root,
                    admission=admission, unit=unit, evidence=evidence))
            detail = step_event(conn, key, unit_id, ASYNC_UNIT_TERMINAL)
            if detail:
                _record_unit_result(conn, key, unit_id, detail)
        finally:
            if reserved is not None:
                reserved.set()
            if plan_path:
                conn.close()

    pending = {unit["unit_id"]: unit for unit in ordered}
    errors = []
    if not plan_path:
        # An in-memory plan DB cannot be shared by check_same_thread threads.
        for unit in ordered:
            run_unit(unit)
        return async_execution.finalize_job(c, key, n02_store, cfg)
    while pending:
        ready = []
        for unit_id, unit in list(pending.items()):
            step = store.get_step(c, key, unit_id)
            if step["status"] in ("COMPLETED", "FAILED", "UNCERTAIN",
                                  "BLOCKED", "CANCELLED"):
                pending.pop(unit_id, None)
                continue
            deps = unit.get("depends_on") or []
            statuses = {dep: store.get_step(c, key, dep)["status"] for dep in deps}
            if all(status == "COMPLETED" for status in statuses.values()):
                ready.append(unit)
                continue
            if any(status not in ("PENDING", "RUNNING", "COMPLETED")
                   for status in statuses.values()):
                _mark_unit_not_started(c, key, unit_id, "SKIPPED",
                                       "DEPENDENCY_NOT_COMPLETED")
                pending.pop(unit_id, None)
        if not ready:
            if pending:
                # A running/uncertain step from an interrupted generation must
                # be left for quarantine/reconcile; never replay it inline.
                break
            break
        admitted = []
        plan = store.get_plan(c, key)
        available = (plan["total_launches"] - plan["launches_used"]
                     - plan["launches_reserved"])
        for unit in ready:
            if available <= 0:
                # Deterministic budget order: unit list order wins, not thread
                # scheduling order.  The per-step CAS remains the final guard.
                _mark_unit_not_started(c, key, unit["unit_id"], "BLOCKED",
                                       "PLAN_BUDGET_EXHAUSTED")
                pending.pop(unit["unit_id"], None)
                continue
            available -= 1
            admitted.append(unit)
        ready = admitted
        if not ready:
            continue
        threads = []
        for unit in ready:
            pending.pop(unit["unit_id"], None)
            reserved = threading.Event()
            thread = threading.Thread(
                target=lambda item=unit, signal=reserved: _capture(
                    item, run_unit, errors, signal),
                name="async-unit-%s" % unit["unit_id"], daemon=True)
            threads.append((thread, reserved))
            thread.start()
            # Start in unit order and let the first unit reserve its launch
            # before the next thread can race for the same budget slot.
            reserved.wait(timeout=10)
        for thread, _reserved in threads:
            thread.join()
        if errors:
            raise errors[0][1]

    return async_execution.finalize_job(c, key, n02_store, cfg)


def _capture(unit, function, errors, reserved=None):
    try:
        function(unit, reserved)
    except BaseException as exc:  # noqa: BLE001 - join then report the first
        errors.append((unit["unit_id"], exc))
        if reserved is not None:
            reserved.set()


def sweep_async(c, root, n02_store, cfg, lease=3,
                checkpoint=lambda phase: None, port=None):
    """Claim and run async jobs; recover expired generations, never replay."""
    import async_execution
    import host_broker_wiring

    from agenthub_orchestration import team_rework
    team_rework.schedule(cfg, n02_store)
    port = port or host_broker_wiring.local_test_port(
        root, request_builder=async_execution.request_for)
    rows = c.execute("""SELECT p.plan_id, p.lease_epoch
        FROM plans p JOIN plan_events e ON p.plan_id=e.plan_id
        WHERE e.event=? AND p.status IN ('VALIDATED','RUNNING','RECOVERY_REQUIRED')
        ORDER BY e.id""", (ASYNC_ADMIT,)).fetchall()
    worked = False
    for key, epoch in rows:
        admission = async_admission(c, key)
        if not admission:
            continue
        steps = store.all_steps(c, key)
        if any(step["status"] == "RUNNING" for step in steps):
            plan = store.get_plan(c, key)
            if plan["owner_token"] is None or plan["lease_expires_at"] <= time.time():
                quarantine_expired(c, key, epoch)
                async_execution.finalize_job(c, key, n02_store, cfg)
                worked = True
            continue
        if (all(step["status"] in ("COMPLETED", "FAILED", "UNCERTAIN") for step in steps)
                and not all(step["status"] == "COMPLETED" for step in steps)):
            if async_execution.finalize_job(c, key, n02_store, cfg):
                worked = True
            continue
        finished = bool(steps) and all(step["status"] == "COMPLETED" for step in steps)
        if not finished and event(c, key, ASYNC_CANCEL):
            # A queued job (or a wave boundary) that was cancelled before the
            # next process started.  Mark every unstarted unit explicitly so
            # finalize_job has one terminal event per unit.
            for step in steps:
                if step["status"] in ("PENDING", "BLOCKED_BY_DEPENDENCY"):
                    _mark_unit_not_started(c, key, step["step_id"], "CANCELLED",
                                           "CANCEL_REQUESTED")
            async_execution.finalize_job(c, key, n02_store, cfg)
            worked = True
            continue
        token = uuid.uuid4().hex
        try:
            claim = store.acquire_plan_lease(c, key, token, lease)
        except store.PlanLeaseConflict:
            continue
        owner = dict(owner_token=token, epoch=claim["epoch"])
        try:
            plan = store.get_plan(c, key)
            if plan["status"] == store.QUARANTINED_PLAN_STATUS:
                # Quarantine already fenced every launch.  Project its terminal
                # evidence once; never cross begin_job or replay a unit.
                async_execution.finalize_job(c, key, n02_store, cfg)
                continue
            if plan["status"] not in ("VALIDATED", "RUNNING"):
                continue
            gate = async_execution.begin_job(n02_store, cfg, admission)
            if gate.get("ok") and gate.get("state") == "RUNNING" and claim["epoch"] > 1:
                try:
                    verified = _recover_wave(c, key, owner, admission, root)
                except (KeyError, TypeError, ValueError, OSError):
                    verified = False
                if not verified:
                    gate = {"ok": False, "code": "RECOVERY_EVIDENCE_INVALID"}
            if finished:
                # No pending unit remains to enforce the approval or report a
                # refusal. Never derive success from unit projections alone.
                if gate.get("ok") and time.time() >= admission["deadline_at"]:
                    gate = {"ok": False, "code": "RECOVERY_DEADLINE_EXPIRED"}
                if gate.get("ok"):
                    gate = async_execution.approval.check_running_unit(
                        cfg, n02_store, admission["job_id"])
                if not gate.get("ok"):
                    async_execution.finalize_job(
                        c, key, n02_store, cfg,
                        recovery_error=gate.get("code") or "RECOVERY_EVIDENCE_INVALID")
                    worked = True
                    continue
            if not gate.get("ok"):
                status = "TIMEOUT" if gate.get("timeout") else "BLOCKED"
                for unit in admission["units"]:
                    if store.get_step(c, key, unit["unit_id"])["status"] not in (
                            "PENDING", "BLOCKED_BY_DEPENDENCY"):
                        continue
                    _mark_unit_not_started(c, key, unit["unit_id"], status,
                                           gate.get("code") or "ADMISSION_REFUSED")
                if status == "BLOCKED":
                    try:
                        n02_store.invalidate(
                            admission["job_id"],
                            reason="ASYNC_ADMISSION_REFUSED:%s" % gate.get("code"),
                            actor="async-supervisor")
                    except Exception:
                        pass
                else:
                    n02_store.event(
                        admission["job_id"], "async_timeout_before_start",
                        actor="async-supervisor", state="APPROVED",
                        detail={"reason_code": gate.get("code")})
                async_execution.finalize_job(c, key, n02_store, cfg)
                worked = True
                continue
            checkpoint("claimed")
            execute_async_plan(c, key, owner, admission, root, lease,
                               checkpoint, port, n02_store, cfg)
            worked = True
        finally:
            store.release_plan_lease(c, key, **owner)
    return worked


def evidence(c, key, port):
    """Read-only reconciliation proposal. Never settles budget by itself."""
    record = status(c, key, port)
    host = record["host"] or {}
    confirmed = record["confirmation"] or {}
    if confirmed:
        started = True
    elif host.get("state") == "NOT_STARTED":
        started = False
    else:
        # No launch fact and no host "not started" record: the operator decides.
        started = None
    proof = dict(launch_id=record["launch_id"], host_state=host.get("state"),
                 host_facts=host.get("facts"),
                 launch_fact_sha256=confirmed.get("fact_sha256"),
                 outcome_fact_sha256=record["outcome_fact_sha256"],
                 tier=confirmed.get("tier") or (record["prepared"] or {}).get("tier"))
    return dict(plan_id=key, attempt_id=record["attempt_id"], run_id=record["run_id"],
                status=record["status"], used=record["used"], reserved=record["reserved"],
                launch_id=record["launch_id"], host_state=host.get("state"),
                launch_fact_verified=confirmed.get("verified"),
                uncertain=record["uncertain"], proposed_started=started,
                evidence=json.dumps(proof, sort_keys=True, default=str))


def async_main(args):
    root = args.root or os.environ.get("AGENTHUB_TEST_DATA_ROOT")
    if (os.name != "nt" or os.environ.get("AGENTHUB_DATA_ROOT_MODE") != "test"
            or not root or not Path(root).is_absolute()
            or os.environ.get("AGENTHUB_DATA_DIR")):
        print(json.dumps(dict(status="BLOCKED",
                              blockers=["WINDOWS_ISOLATED_TEST_ROOT_REQUIRED"])))
        raise SystemExit(3)
    if not args.n02_config:
        print(json.dumps(dict(status="BLOCKED",
                              blockers=["N02_CONFIG_REQUIRED"])))
        raise SystemExit(3)
    from n02 import config as n02_config
    from n02 import store as n02_store

    # The supervisor is given the isolated root explicitly.  In TEST mode the
    # generic resolver refuses a migrated root that still carries production
    # approval evidence, so bind the already-validated root for this process.
    cfg = n02_config.load(Path(args.n02_config), host_root=root)
    plans = Path(args.plans) if args.plans else Path(root) / "var" / "async_jobs" / "plans.sqlite3"
    plans.parent.mkdir(parents=True, exist_ok=True)
    if not plans.is_file():
        store.init_plan_db(str(plans))
    import async_execution
    import host_broker_wiring

    port = host_broker_wiring.local_test_port(
        root, request_builder=async_execution.request_for)
    with closing(n02_store.TaskStore(cfg.ledger)) as ledger, \
            closing(store.connect(str(plans))) as c:
        while True:
            try:
                worked = sweep_async(c, root, ledger, cfg, lease=args.lease, port=port)
            except (OSError, store.PlanStoreError, n02_store.StoreError,
                    subprocess.SubprocessError, sqlite3.OperationalError,
                    ports.PortError, ValueError) as exc:
                if args.action == "async-once":
                    raise
                print("async supervisor sweep failed: %s: %s"
                      % (type(exc).__name__, exc), file=sys.stderr, flush=True)
                time.sleep(1)
                continue
            if args.action == "async-once":
                print(json.dumps(dict(status="OK", worked=bool(worked),
                                      test_only=True, model_requests=0)))
                return
            if not worked:
                time.sleep(.2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("submit", "cancel", "status", "evidence",
                                           "once", "serve", "async-once", "async-serve"))
    parser.add_argument("request", nargs="?")
    parser.add_argument("--delay-ms", type=int, default=500)
    parser.add_argument("--timeout-ms", type=int, default=5000)
    parser.add_argument("--mode", choices=("ok", "tree", "fail"), default="ok")
    parser.add_argument("--root", help="isolated TEST_DATA_ROOT for async jobs")
    parser.add_argument("--plans", help="Engine plan database for async jobs")
    parser.add_argument("--n02-config", help="N02 config JSON for async jobs")
    parser.add_argument("--lease", type=float, default=3)
    parser.add_argument("--port", choices=("fixture", "broker"), default="fixture",
                        help="fixture = TEST_ONLY local gate; broker = Host Broker profile")
    parser.add_argument("--port-profile", help="absolute path of a Supervisor Port Profile")
    args = parser.parse_args()
    if args.action in ("async-once", "async-serve"):
        return async_main(args)
    root = os.environ.get("AGENTHUB_TEST_DATA_ROOT")
    if (os.name != "nt" or os.environ.get("AGENTHUB_DATA_ROOT_MODE") != "test"
            or not root or not Path(root).is_absolute() or os.environ.get("AGENTHUB_DATA_DIR")):
        parser.error("Windows and an isolated absolute TEST_DATA_ROOT required")
    with closing(sqlite3.connect(":memory:")) as probe:
        try:
            probe.execute("SELECT json_extract('{}', '$.attempt_id')")
        except sqlite3.OperationalError:
            parser.error("Engine requires SQLite JSON support (tested with Python 3.12)")
    db = Path(root) / "b06-fixture" / "plans.sqlite"
    if args.action in ("submit", "serve", "once"):
        store.init_plan_db(str(db))
    elif not db.is_file():
        parser.error("unknown database")
    port = None
    if args.action in ("serve", "once", "status", "evidence"):
        if args.port == "broker":
            import host_broker_wiring
            try:
                port = host_broker_wiring.port_from_profile(args.port_profile, root)
            except host_broker_wiring.WiringBlocked as exc:
                # Fail closed: a blocked profile must not fall back to a local
                # gate, and must not look like a finished sweep.
                print(json.dumps(dict(status="BLOCKED", blockers=exc.blockers,
                                      profile=args.port_profile)))
                raise SystemExit(3)
        else:
            port = ports.fixture_port()
    with closing(store.connect(str(db))) as c:
        if args.action in ("serve", "once"):
            while True:
                try:
                    worked = sweep(c, port=port)
                except (OSError, store.PlanStoreError, subprocess.SubprocessError,
                        sqlite3.OperationalError, ports.PortError) as exc:
                    if args.action == "once":
                        raise
                    # Never restart in-flight work. The next sweep fences
                    # unfinished attempts, including lost disk acknowledgements.
                    print(f"supervisor sweep failed: {type(exc).__name__}: {exc}",
                          file=sys.stderr, flush=True)
                    time.sleep(1)
                    continue
                if args.action == "once":
                    return
                if not worked:
                    time.sleep(.2)
        if not args.request:
            parser.error("request ID required")
        key = "b06-" + args.request
        if args.action == "submit":
            submit(c, args.request, args.delay_ms, args.timeout_ms, args.mode)
        if args.action == "cancel":
            result = cancel(c, key)
        elif args.action == "evidence":
            result = evidence(c, key, port)
        else:
            result = status(c, key, port)
        print(json.dumps(result))


if __name__ == "__main__":
    main()
