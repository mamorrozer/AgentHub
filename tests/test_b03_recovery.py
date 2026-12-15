"""Synthetic plans only. Separate Python processes own separate SQLite connections."""
from contextlib import closing
from hashlib import sha256
import os
from threading import Barrier
from types import SimpleNamespace
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ENGINE = Path(__file__).resolve().parents[1] / "src" / "engine"
sys.path.insert(0, str(ENGINE))
try:
    import plan_store as store
    from plan_scheduler import BoundedDagExecutor
    from _orphan_recovery import quarantine_expired
finally:
    sys.path.pop(0)


def fence(step):
    return dict(owner_token="owner", epoch=1, attempt_id="att-" + step)


def spec():
    budget = {"total_launches": 0}
    return SimpleNamespace(
        plan_id="batch", version="1", fingerprint="fixture", md_sha256="md",
        md_semantic_sha256="semantic", raw={"budget": budget}, budget=budget,
        steps=[dict(step_id=s, task_id=s, seq=i, route_level="L0",
                    execution_mode="LOCAL_DETERMINISTIC", task_type="fixture",
                    budget={"max_launches": 0}) for i, s in enumerate("abc")])


def supervise(c, db):
    lease = store.acquire_plan_lease(c, "batch", "service", 60)
    owner = dict(owner_token="service", epoch=lease["epoch"])
    sync = Barrier(3, timeout=5)

    def run(step):
        sid = step["step_id"]
        f = dict(owner, attempt_id="job-" + sid)
        with closing(store.connect(db)) as worker:
            store.try_start_step(worker, "batch", sid, **f)
            sync.wait()
            output = Path(db).parent / f["attempt_id"]
            output.mkdir()
            data = sid.encode()
            (output / "result").write_bytes(data)
            store.set_step_status(worker, "batch", sid, "COMPLETED", f,
                                  artifact_path=str(output / "result"),
                                  artifact_sha256=sha256(data).hexdigest())
            return "COMPLETED"

    def status(sid):
        return store.get_step(c, "batch", sid)["status"]

    executor = BoundedDagExecutor(
        spec(), max_concurrency=3, read_status=status, run_step=run,
        mark_blocked=lambda *_: None,
        heartbeat=lambda: store.renew_plan_lease(c, "batch", lease_seconds=60, **owner))
    executor.set_heartbeat_interval(0.1)
    try:
        store.set_plan_status(c, "batch", "RUNNING", fence=owner)
        report = executor.run()
        if report["lease_lost"] or any(status(s) != "COMPLETED" for s in "abc"):
            raise RuntimeError(report)
        store.set_plan_status(c, "batch", "COMPLETED", fence=owner)
        print(report["steps_executed"])
    finally:
        store.release_plan_lease(c, "batch", **owner)


def child(db, action):
    c = store.connect(db)
    if action == "submit":
        print(store.create_or_get_plan(c, spec(), Path(db).parent)["plan_id"], flush=True)
        os._exit(0)
    if action == "service":
        supervise(c, db)
    if action == "read":
        for row in store.all_steps(c, "batch"):
            expected = Path(db).parent / ("job-" + row["step_id"]) / "result"
            if row["artifact_path"] != str(expected):
                raise RuntimeError("unexpected location")
            data = expected.read_bytes()
            print(data.decode() if sha256(data).hexdigest() == row["artifact_sha256"]
                  else "MISMATCH")
    if action == "crash":
        store.acquire_plan_lease(c, "p", "owner", 300)
        for s in "abc":
            f = fence(s)
            store.try_start_step(c, "p", s, **f)
            store.reserve_launch(c, "p", s, f, run_id=s)
            if s != "a":
                store.record_launch_intent(c, "p", s, s, f)
            if s == "c":
                store.confirm_launch(c, "p", s, f, run_id=s, pid=os.getpid(), source="fixture")
        os._exit(71)
    if action == "mid_recovery":
        with patch.object(store, "_event", side_effect=lambda *args: os._exit(72)):
            quarantine_expired(c, "p", 1)
    if action == "recover":
        print(len(quarantine_expired(c, "p", 1)))
    if action.startswith("reserve"):
        s = action[-1]
        try:
            store.reserve_launch(c, "p", s, fence(s), run_id=s)
            print("won")
        except store.PlanBudgetExhausted:
            print("full")
    c.close()


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = str(Path(tmp.name) / "plan.sqlite")
        self.c = c = store.connect(store.init_plan_db(self.db))
        self.addCleanup(c.close)
        with c:
            c.execute("""INSERT INTO plans
                (plan_id,plan_version,plan_sha256,plan_md_sha256,total_launches,status)
                VALUES ('p','1','fake','fake',3,'RUNNING')""")
            for i, s in enumerate("abc"):
                c.execute("""INSERT INTO plan_steps
                    (plan_id,step_id,seq,route_level,execution_mode,task_type,
                     contract_json,status,launches_cap)
                    VALUES ('p',?,?,'L0','LOCAL_DETERMINISTIC','fake',
                            '{"dependencies":[]}', 'PENDING',1)""", (s, i))

    def command(self, action):
        return [sys.executable, "-B", __file__, self.db, action]

    def race(self, actions):
        children = [subprocess.Popen(self.command(a), stdout=subprocess.PIPE, text=True)
                    for a in actions]
        results = []
        for p in children:
            results.append(p.communicate(timeout=20)[0].strip())
            self.assertEqual(p.returncode, 0)
        return sorted(results)

    def test_crash_inside_recovery_then_two_reapers(self):
        c = self.c
        self.assertEqual(subprocess.call(self.command("crash"), timeout=20), 71)
        self.assertEqual(quarantine_expired(c, "p", 1), [])
        with c:
            c.execute("UPDATE plans SET lease_expires_at=1")
        self.assertEqual(subprocess.call(self.command("mid_recovery"), timeout=20), 72)
        self.assertEqual(len(store.stale_running_steps(c, "p")), 3)
        self.assertEqual(store.get_plan(c, "p")["lease_epoch"], 1)
        self.assertEqual(self.race(["recover", "recover"]), ["0", "3"])
        self.assertEqual(store.get_plan(c, "p")["status"], "RECOVERY_REQUIRED")
        self.assertEqual([s["status"] for s in store.all_steps(c, "p")], ["UNCERTAIN"] * 3)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM plan_events WHERE "
                                   "event='ORPHANED_RUN_RECOVERED'").fetchone()[0], 3)
        with self.assertRaises(store.FenceViolation):
            store.set_step_status(c, "p", "c", "COMPLETED", fence("c"))
        self.assertEqual(store.budget_invariants(c, "p")["reserved"], 2)
        for s in "ab":
            args = dict(attempt_id="att-" + s, run_id=s, started=s == "b",
                        by="test", reason="fixture", evidence="synthetic receipt")
            store.reconcile_launch_budget(c, "p", s, **args)
            with self.assertRaises(store.PlanStateError):
                store.reconcile_launch_budget(c, "p", s, **args)
        report = store.budget_invariants(c, "p")
        self.assertTrue(report["ok"])
        self.assertEqual((report["used"], report["reserved"]), (2, 0))
        lease = store.acquire_plan_lease(c, "p", "new", 300)
        with self.assertRaises(store.StepCasConflict):
            store.try_start_step(c, "p", "a", "new", lease["epoch"])

    def test_registration_rechecks_artifact_root_after_race(self):
        # Force the other writer to win just before this BEGIN acquires its lock.
        def winner(sql):
            if sql == "BEGIN IMMEDIATE":
                with closing(store.connect(self.db)) as other:
                    store.create_or_get_plan(other, spec(), self.db + "-winner")

        self.c.set_trace_callback(winner)
        try:
            with self.assertRaisesRegex(store.PlanStateError, "artifact root"):
                store.create_or_get_plan(self.c, spec(), self.db + "-loser")
        finally:
            self.c.set_trace_callback(None)
        self.assertEqual(store.get_plan(self.c, "batch")["artifact_root"], self.db + "-winner")

    def test_producer_exit_duplicate_submit_and_fresh_reader(self):
        def call(action):
            return subprocess.check_output(self.command(action), text=True, timeout=20).splitlines()

        self.assertEqual(call("submit"), ["batch"])
        self.assertEqual(call("submit"), ["batch"])
        self.assertEqual(call("service"), ["3"])
        self.assertEqual(call("read"), list("abc"))
        self.assertEqual(call("service"), ["0"])
        self.assertEqual(call("read"), list("abc"))
        (Path(self.db).parent / "job-b" / "result").write_bytes(b"changed")
        self.assertEqual(call("read"), ["a", "MISMATCH", "c"])

    def test_last_slot(self):
        with self.c:
            self.c.execute("UPDATE plans SET total_launches=1")
        store.acquire_plan_lease(self.c, "p", "owner", 300)
        for s in "abc":
            store.try_start_step(self.c, "p", s, **fence(s))
        self.assertEqual(self.race(["reserve" + s for s in "abc"]), ["full", "full", "won"])
        self.assertTrue(store.budget_invariants(self.c, "p")["ok"])

    def test_heartbeat_and_epoch_change_defeat_stale_scan(self):
        c = self.c
        store.acquire_plan_lease(c, "p", "owner", 300)
        store.try_start_step(c, "p", "a", **fence("a"))
        store.renew_plan_lease(c, "p", "owner", 300, epoch=1)
        self.assertEqual(quarantine_expired(c, "p", 1), [])
        with c:
            c.execute("UPDATE plans SET lease_expires_at=1")
        store.acquire_plan_lease(c, "p", "other", 300)
        with c:
            c.execute("UPDATE plans SET lease_expires_at=1")
        self.assertEqual(quarantine_expired(c, "p", 1), [])
        self.assertEqual(quarantine_expired(c, "p", 2), ["a"])


if __name__ == "__main__":
    child(*sys.argv[1:])
