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
from _fixture_job import FixtureJob, observe

STEP = "fixture"
ADMIT = "B06_TEST_ADMITTED"
CANCEL = "B06_CANCEL_REQUESTED"
PERMIT = "B06_GATE_CONSUMED"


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


def status(c, key):
    with c:
        c.execute("BEGIN")
        if not event(c, key, ADMIT):
            raise KeyError(key)
        plan = store.get_plan(c, key)
        step = store.get_step(c, key, STEP)
        gate = event(c, key, PERMIT)
        cancelled = bool(event(c, key, CANCEL))
        terminal = event(c, key, "B06_TERMINAL")
    state = terminal["status"] if terminal else step["status"]
    if state == "RUNNING" and plan["lease_expires_at"] <= time.time():
        state = "UNCERTAIN"
    return dict(plan_id=key, status=state, epoch=plan["lease_epoch"],
                expires=plan["lease_expires_at"], attempt_id=step["attempt_id"],
                run_id=step["launch_run_id"], phase=step["launch_phase"],
                cancel_requested=cancelled, used=plan["launches_used"],
                reserved=plan["launches_reserved"], root_process=observe(gate),
                gate=gate, terminal=terminal, test_only=True, model_requests=0)


def finish(c, key, fence, outcome, **proof):
    with locked(c):
        _, step = store._assert_step_fence(c, key, STEP, fence)
        if step["launches_reserved"]:
            raise store.PlanStateError("unresolved launch")
        # Engine's step vocabulary lacks CANCELLED/TIMEOUT. Preserve reason
        # and full outcome atomically in the same plan, including late cancels.
        state = outcome if outcome in ("COMPLETED", "FAILED") else "FAILED"
        detail = dict(status=outcome, attempt_id=fence["attempt_id"],
                      run_id=step["launch_run_id"], **proof)
        store._update_step(c, key, STEP, state, dict(run_id=step["launch_run_id"],
                           error_code=None if state == "COMPLETED" else outcome))
        c.execute("UPDATE plans SET status=?, updated_at=? WHERE plan_id=?",
                  (state, store._now(), key))
        store._event(c, key, STEP, "B06_TERMINAL", detail)
        store._event(c, key, None, "PLAN_STATUS", dict(status=state))


def consume(c, key, fence, run, job):
    with locked(c):
        _, row = store._assert_step_fence(c, key, STEP, fence)
        if (row["launch_run_id"] != run or row["launch_phase"] != "INTENT"
                or row["launches_reserved"] != 1 or event(c, key, PERMIT)):
            raise store.FenceViolation("no unused permit")
        if event(c, key, CANCEL):
            return False
        store._event(c, key, STEP, PERMIT, dict(**job.identity, run_id=run,
                     epoch=fence["epoch"], attempt_id=fence["attempt_id"]))
    return True


def execute(c, key, owner, inputs, lease, checkpoint):
    attempt, run = uuid.uuid4().hex, uuid.uuid4().hex
    f = dict(owner, attempt_id=attempt)
    store.try_start_step(c, key, STEP, **f)
    store.set_plan_status(c, key, "RUNNING", fence=owner)
    if event(c, key, CANCEL):
        finish(c, key, f, "CANCELLED", prevented=True)
        return
    with closing(FixtureJob(inputs["delay_ms"], inputs["mode"])) as job:
        store.reserve_launch(c, key, STEP, f, run_id=run)
        store.record_launch_intent(c, key, STEP, run, f)
        checkpoint("intent")
        allowed = consume(c, key, f, run, job)
        if allowed:
            checkpoint("permit")
            # Serialize the tiny local pipe write with cancellation and
            # takeover. Never hold SQLite over a remote RPC.
            with locked(c):
                store._assert_step_fence(c, key, STEP, f)
                allowed = not event(c, key, CANCEL)
                if allowed:
                    deadline = time.monotonic() + inputs["timeout_ms"] / 1000
                    job.start()
        if not allowed:
            job.stop()
            store.release_launch(c, key, STEP, "gate closed", f, run_id=run, start_prevented=True)
            finish(c, key, f, "CANCELLED", prevented=True, tree_empty=True)
            return
        checkpoint("sent")
        store.confirm_launch(c, key, STEP, f, run_id=run, pid=job.child.pid,
                             source="TEST_ONLY_JOB_GATE", proof=job.identity)
        heartbeat = 0
        while True:
            now = time.monotonic()
            if now >= heartbeat:
                store.renew_plan_lease(c, key, **owner, lease_seconds=lease)
                heartbeat = now + lease / 4
            code = job.child.poll()
            count = job.active()
            if code is not None and count == 0:
                outcome = "COMPLETED" if code == 0 else "FAILED"
                break
            if count >= 2:
                checkpoint("tree")
            cancelled = event(c, key, CANCEL)
            if cancelled or now >= deadline:
                outcome = "CANCELLED" if cancelled else "TIMEOUT"
                job.stop()
                break
            time.sleep(min(.04, lease / 10))
        finish(c, key, f, outcome, exit_code=job.child.returncode, tree_empty=True)


def sweep(c, lease=3, checkpoint=lambda phase: None):
    """Recover expired generations first, then run at most one pending plan."""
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
            execute(c, key, owner, inputs, lease, checkpoint)
            return True
        finally:
            store.release_plan_lease(c, key, **owner)
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("submit", "cancel", "status", "once", "serve"))
    parser.add_argument("request", nargs="?")
    parser.add_argument("--delay-ms", type=int, default=500)
    parser.add_argument("--timeout-ms", type=int, default=5000)
    parser.add_argument("--mode", choices=("ok", "tree", "fail"), default="ok")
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
    with closing(store.connect(str(db))) as c:
        if args.action in ("serve", "once"):
            while True:
                try:
                    worked = sweep(c)
                except (OSError, store.PlanStoreError, subprocess.SubprocessError,
                        sqlite3.OperationalError) as exc:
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
        result = cancel(c, key) if args.action == "cancel" else status(c, key)
        print(json.dumps(result))


if __name__ == "__main__":
    main()
