"""Windows synthetic cross-process failures. No provider, no real service."""
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src" / "engine"), str(ROOT / "src"), str(ROOT)]
try:
    import execution_supervisor as sup
    import plan_store as store
    from _fixture_job import FixtureJob
finally:
    del sys.path[:2]

CLI = [sys._base_executable, "-I", "-B", str(ROOT / "src" / "engine" / "execution_supervisor.py")]


def until(fn):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(.025)
    raise AssertionError("observation timed out")


def crash(db, point):
    def inject(phase):
        if point == phase:
            os._exit(71)
    with closing(store.connect(db)) as c:
        sup.sweep(c, checkpoint=inject)


@unittest.skipUnless(os.name == "nt", "Windows Jobs")
class SupervisorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = dict(os.environ, AGENTHUB_TEST_DATA_ROOT=tmp.name, AGENTHUB_DATA_ROOT_MODE="test")
        self.env.pop("AGENTHUB_DATA_DIR", None)
        self.db = str(Path(tmp.name) / "b06-fixture/plans.sqlite")
        store.init_plan_db(self.db)
        self.c = store.connect(self.db)
        self.addCleanup(self.c.close)

    def spawn(self, *cmd):
        p = subprocess.Popen(cmd, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)

        def cleanup():
            if p.poll() is None:
                p.kill()
            p.wait(timeout=5)
        self.addCleanup(cleanup)
        return p

    def inject(self, point):
        p = self.spawn(sys.executable, "-I", "-B", __file__, self.db, point)
        self.assertEqual(p.wait(timeout=15), 71)

    def expire(self):
        self.c.execute("UPDATE plans SET lease_expires_at=0")

    def test_leader_exit_independent_service_heartbeat_and_peer(self):
        service = self.spawn(*CLI, "serve")
        result = subprocess.check_output(CLI + ["submit", "first", "--delay-ms", "4000"],
                                         env=self.env, timeout=10)
        key = json.loads(result)["plan_id"]
        read = lambda: sup.status(self.c, key)
        until(lambda: read()["root_process"] == "ALIVE")
        first = read()
        self.assertEqual(first["status"], "RUNNING")
        self.assertEqual(sup.observe(dict(first["gate"], creation_ticks=0)), "PID_REUSED")
        peer = self.spawn(*CLI, "once")
        self.assertEqual(peer.wait(timeout=10), 0)
        until(lambda: read()["expires"] > first["expires"])
        until(lambda: read()["status"] == "COMPLETED")
        self.assertEqual(read()["used"], 1)
        self.assertEqual(read()["epoch"], first["epoch"])
        self.assertIsNone(service.poll())
        self.assertTrue(read()["terminal"]["tree_empty"])

    def test_dual_slot_race_and_immutable_submit(self):
        key = sup.submit(self.c, "race")
        self.assertEqual(key, sup.submit(self.c, "race"))
        with self.assertRaises(store.PlanStateError):
            sup.submit(self.c, "race", 1)
        peers = [self.spawn(*CLI, "once") for _ in range(2)]
        self.assertEqual([p.wait(timeout=10) for p in peers], [0, 0])
        events = store.events(self.c, key)
        for name in (sup.ADMIT, sup.PERMIT, "STEP_STARTED", "LAUNCH_CONFIRMED"):
            self.assertEqual(sum(e["event"] == name for e in events), 1)
        self.assertFalse(sup.sweep(self.c))

    def test_claim_crash_and_durable_pending_cancel(self):
        key = sup.submit(self.c, "pending")
        self.inject("claimed")
        self.assertFalse(sup.sweep(self.c))
        self.assertEqual(self.spawn(*CLI, "cancel", "pending").wait(timeout=5), 0)
        self.expire()
        self.assertTrue(sup.sweep(self.c))
        record = sup.status(self.c, key)
        self.assertEqual((record["status"], record["used"], record["epoch"]), ("CANCELLED", 0, 2))
        self.assertIsNone(record["gate"])

    def test_cancel_after_permit_before_send(self):
        key = sup.submit(self.c, "cancel")
        with closing(store.connect(self.db)) as other:
            sup.sweep(self.c, checkpoint=lambda phase: sup.cancel(other, key) if phase == "permit" else None)
        record = sup.status(self.c, key)
        self.assertEqual((record["status"], record["phase"], record["used"]), ("CANCELLED", "RELEASED", 0))

    def test_live_tree_cancel(self):
        key = sup.submit(self.c, "tree", 8000, 10000, "tree")

        def inject(phase):
            if phase == "tree":
                self.assertEqual(self.spawn(*CLI, "cancel", "tree").wait(timeout=5), 0)
        sup.sweep(self.c, checkpoint=inject)
        record = sup.status(self.c, key)
        self.assertEqual((record["status"], record["used"]), ("CANCELLED", 1))
        self.assertTrue(record["terminal"]["tree_empty"])

    def test_timeout_descendant_and_exit_failure(self):
        for mode, outcome in (("tree", "TIMEOUT"), ("fail", "FAILED")):
            key = sup.submit(self.c, mode, 5, 600, mode)
            sup.sweep(self.c)
            rec = sup.status(self.c, key)
            self.assertEqual(rec["status"], outcome)
            self.assertTrue(rec["terminal"]["tree_empty"])
            if mode == "fail":
                self.assertEqual(rec["terminal"]["exit_code"], 17)

    def test_orphans_before_and_after_send_and_tree(self):
        for phase in ("intent", "permit", "sent", "tree"):
            with self.subTest(phase=phase):
                key = sup.submit(self.c, phase, 10000, 20000, "tree")
                self.inject(phase)
                before = sup.status(self.c, key)
                if phase != "intent":
                    until(lambda: sup.status(self.c, key)["root_process"] in ("GONE", "EXITED"))
                sup.cancel(self.c, key)
                self.expire()
                self.assertEqual(sup.status(self.c, key)["status"], "UNCERTAIN")
                self.assertFalse(sup.sweep(self.c))
                self.assertFalse(sup.sweep(self.c))
                after = sup.status(self.c, key)
                self.assertTrue(after["cancel_requested"])
                self.assertEqual(after["epoch"], before["epoch"] + 1)
                self.assertEqual((after["status"], after["used"], after["reserved"]),
                                 ("UNCERTAIN", int(phase == "tree"), int(phase != "tree")))
                self.assertEqual(store.get_step(self.c, key, sup.STEP)["attempt_count"], 1)

    def test_stalled_owner_fenced_at_gate(self):
        key = sup.submit(self.c, "paused")
        with closing(store.connect(self.db)) as other:
            def recover(phase):
                if phase == "permit":
                    other.execute("UPDATE plans SET lease_expires_at=0")
                    self.assertFalse(sup.sweep(other))
            with patch.object(FixtureJob, "start") as start, self.assertRaises(store.FenceViolation):
                sup.sweep(self.c, checkpoint=recover)
            start.assert_not_called()
        self.assertEqual(sup.status(self.c, key)["status"], "UNCERTAIN")

    def test_real_service_kill_and_restart_after_natural_expiry(self):
        from agenthub_host.windows import _native

        key = sup.submit(self.c, "restart", 20000, 25000, "tree")
        service = self.spawn(*CLI, "serve")
        read = lambda: sup.status(self.c, key)
        until(lambda: read()["phase"] == "CONFIRMED")
        root = read()["gate"]
        api = _native()
        pid = until(lambda: api.live_descendants(root["pid"]))[0]
        handle = api.kernel32.OpenProcess(api.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        self.assertTrue(handle)
        try:
            child = dict(pid=pid, creation_ticks=api.measure_process(handle)["creation_ticks"])
        finally:
            api.kernel32.CloseHandle(handle)
        self.assertEqual(sup.observe(child), "ALIVE")
        service.kill()
        service.wait(timeout=5)
        for identity in (root, child):
            until(lambda: sup.observe(identity) in ("EXITED", "GONE", "PID_REUSED"))
        sup.cancel(self.c, key)
        self.spawn(*CLI, "serve")
        until(lambda: store.get_plan(self.c, key)["status"] == "RECOVERY_REQUIRED")
        after = read()
        self.assertEqual((after["status"], after["used"], after["cancel_requested"]),
                         ("UNCERTAIN", 1, True))
        self.assertEqual(after["gate"], root)

    def test_lost_ack_exact_manual_settlement_never_replays(self):
        key = sup.submit(self.c, "receipt", 10000)
        self.inject("sent")
        self.expire()
        sup.sweep(self.c)
        before = sup.status(self.c, key)
        evidence = dict(attempt_id=before["attempt_id"], run_id=before["run_id"],
                        by="fixture-operator", reason="test only",
                        evidence="synthetic positive receipt", started=True)
        with self.assertRaises(store.PlanStateError):
            store.reconcile_launch_budget(self.c, key, sup.STEP, **dict(evidence, run_id="wrong"))
        store.reconcile_launch_budget(self.c, key, sup.STEP, **evidence)
        with self.assertRaises(store.PlanStateError):
            store.reconcile_launch_budget(self.c, key, sup.STEP, **evidence)
        self.assertFalse(sup.sweep(self.c))
        after = sup.status(self.c, key)
        self.assertEqual((after["used"], after["reserved"], after["status"]), (1, 0, "UNCERTAIN"))

    def test_foreign_plan_ignored(self):
        store.create_or_get_plan(self.c, sup.spec_for("foreign", 5, 50, "ok"))
        self.assertFalse(sup.sweep(self.c))
        with self.assertRaises(ValueError):
            sup.submit(self.c, "foreign", 5, 50)


if __name__ == "__main__":
    crash(*sys.argv[1:])
