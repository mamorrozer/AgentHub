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


@contextmanager
def locked(c):
    if store.current_fence() is not None:
        raise store.FenceViolation("host operation only")
    with c:
        c.execute("BEGIN IMMEDIATE")
        yield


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


def finish(c, key, fence, outcome, unresolved=False, **proof):
    with locked(c):
        _, step = store._assert_step_fence(c, key, STEP, fence)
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
            store._update_step(c, key, STEP, "UNCERTAIN",
                               dict(fields, verdict="UNCERTAIN"))
        else:
            store._update_step(c, key, STEP, state, fields)
        c.execute("UPDATE plans SET status=?, updated_at=? WHERE plan_id=?",
                  (state, store._now(), key))
        store._event(c, key, STEP, "B06_TERMINAL", detail)
        store._event(c, key, None, "PLAN_STATUS", dict(status=state))


def consume(c, key, fence, run, prepared):
    """Consume the single gate permit, bound to the prepared launch identity."""
    with locked(c):
        _, row = store._assert_step_fence(c, key, STEP, fence)
        if (row["launch_run_id"] != run or row["launch_phase"] != "INTENT"
                or row["launches_reserved"] != 1 or event(c, key, PERMIT)):
            raise store.FenceViolation("no unused permit")
        if event(c, key, CANCEL):
            return False
        store._event(c, key, STEP, PERMIT, dict(**prepared.identity, run_id=run,
                     epoch=fence["epoch"], attempt_id=fence["attempt_id"],
                     launch_id=prepared.launch_id, tier=prepared.tier,
                     port=prepared.port_name))
    return True


def execute(c, key, owner, inputs, lease, checkpoint, port):
    attempt, run = uuid.uuid4().hex, uuid.uuid4().hex
    f = dict(owner, attempt_id=attempt)
    store.try_start_step(c, key, STEP, **f)
    store.set_plan_status(c, key, "RUNNING", fence=owner)
    if event(c, key, CANCEL):
        finish(c, key, f, "CANCELLED", prevented=True)
        return
    scope = ports.LaunchScope(key, STEP, run, attempt, owner["epoch"])
    store.reserve_launch(c, key, STEP, f, run_id=run)
    store.record_launch_intent(c, key, STEP, run, f)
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
        store.release_launch(c, key, STEP, exc.code, f, run_id=run, start_prevented=True)
        finish(c, key, f, "FAILED", prevented=True, tree_empty=True,
               reason_code=exc.code, port=port.name, tier=port.evidence_tier)
        return
    try:
        # Persist the measured identity before anything may cross the start
        # gate, so a crash here leaves a reconcilable record and not a guess.
        with locked(c):
            store._assert_step_fence(c, key, STEP, f)
            store._event(c, key, STEP, PREPARED, dict(
                run_id=run, attempt_id=attempt, port=port.name,
                **prepared.record()))
        allowed = consume(c, key, f, run, prepared)
        started = None
        if allowed:
            checkpoint("permit")
            # Serialize the bounded local start with cancellation and takeover.
            # Port implementations must keep start() local: no remote RPC may
            # ever run while the plan ledger write lock is held.
            with locked(c):
                store._assert_step_fence(c, key, STEP, f)
                allowed = not event(c, key, CANCEL)
                if allowed:
                    # A host that owns the timeout only needs a watchdog past it;
                    # its own poll decides and journals TIMEOUT.
                    requested = inputs["timeout_ms"] / 1000
                    if port.enforces_timeout:
                        deadline = time.monotonic() + max(1.0, requested) + 3.0
                    else:
                        deadline = time.monotonic() + requested
                    started = port.start(prepared)
        if not allowed:
            port.close(prepared)
            store.release_launch(c, key, STEP, "gate closed", f, run_id=run,
                                 start_prevented=True)
            finish(c, key, f, "CANCELLED", prevented=True, tree_empty=True)
            return
        if started.get("state") != "RUNNING" or started.get("verified") is False:
            # The start may have happened but its evidence does not hold, so the
            # tree is destroyed and the launch stays unproven.  Budget is not
            # returned: a process may have run.
            stopped = port.cancel(prepared, "UNVERIFIED_LAUNCH")
            port.close(prepared)
            with locked(c):
                store._assert_step_fence(c, key, STEP, f)
                store._event(c, key, STEP, PORT_REFUSED, dict(
                    run_id=run, attempt_id=attempt, launch_id=prepared.launch_id,
                    reason_code=started.get("reason_code") or "START_NOT_RUNNING",
                    state=started.get("state"), fact_sha256=started.get("fact_sha256"),
                    tree_empty=stopped.get("tree_empty"), exit_code=stopped.get("exit_code")))
            finish(c, key, f, "UNKNOWN", exit_code=stopped.get("exit_code"),
                   tree_empty=stopped.get("tree_empty"), uncertain=True,
                   unresolved=True, launch_id=prepared.launch_id,
                   tier=port.evidence_tier,
                   reason_code=started.get("reason_code") or "START_NOT_RUNNING")
            return
        checkpoint("sent")
        store.confirm_launch(c, key, STEP, f, run_id=run, pid=prepared.pid,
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
            cancelled = event(c, key, CANCEL)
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
        finish(c, key, f, outcome, exit_code=result.get("exit_code"),
               tree_empty=result.get("tree_empty"), launch_id=prepared.launch_id,
               outcome_fact_sha256=result.get("fact_sha256"),
               fact_verified=result.get("verified"), tier=port.evidence_tier,
               port=port.name, uncertain=outcome == "UNKNOWN",
               reason_code=reason_code or result.get("reason_code"))
    finally:
        port.close(prepared)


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("submit", "cancel", "status", "evidence",
                                           "once", "serve"))
    parser.add_argument("request", nargs="?")
    parser.add_argument("--delay-ms", type=int, default=500)
    parser.add_argument("--timeout-ms", type=int, default=5000)
    parser.add_argument("--mode", choices=("ok", "tree", "fail"), default="ok")
    parser.add_argument("--port", choices=("fixture", "broker"), default="fixture",
                        help="fixture = TEST_ONLY local gate; broker = Host Broker profile")
    parser.add_argument("--port-profile", help="absolute path of a Supervisor Port Profile")
    args = parser.parse_args()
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
