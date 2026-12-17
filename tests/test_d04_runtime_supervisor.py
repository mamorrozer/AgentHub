"""R17 D04: the supervisor driven by the real Host Broker lifecycle.

Everything here runs real local Windows processes under a real kill-on-close
Job, a real replay journal and real P-256 signed launch/outcome facts.  The
isolation backend is the LOCAL_JOB_ONLY profile, so nothing in this file is
provider acceptance, model output or evidence of an OS sandbox.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src" / "engine"), str(ROOT)]
try:
    import execution_supervisor as sup
    import plan_store as store
    import launch_port as ports
    import host_broker_wiring as wiring
    import _fixture_broker as fixture
    from agenthub_host.state import ReplayJournal
finally:
    del sys.path[:2]

# The supervisor child must run under the same interpreter as the test process:
# the installed .venv carries the credentials/port dependencies, while the bare
# setup-python base interpreter used by CI does not.  Keep -I/-B for isolation.
CLI = [sys.executable, "-I", "-B", str(ROOT / "src" / "engine" / "execution_supervisor.py")]
PROBE = str(ROOT / "tests" / "d04_supervisor_probe.py")


def until(fn, timeout=25):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(.05)
    raise AssertionError("observation timed out")


def process_state(identity):
    from _fixture_job import observe
    return observe(identity)


@unittest.skipUnless(os.name == "nt", "Windows Jobs and CNG verification")
class RuntimeSupervisorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.env = dict(os.environ, AGENTHUB_DATA_ROOT_MODE="test",
                        AGENTHUB_TEST_DATA_ROOT=self.root)
        self.env.pop("AGENTHUB_DATA_DIR", None)
        self.profile = Path(self.root) / "port.json"
        self.profile.write_text(json.dumps(
            {"schema": "agenthub.supervisor-port-profile/1", "mode": "local-test"}))
        self.db = str(Path(self.root) / "b06-fixture/plans.sqlite")
        store.init_plan_db(self.db)
        self.c = store.connect(self.db)
        self.addCleanup(self.c.close)

    # -- helpers ---------------------------------------------------------
    def port(self, catalogue=None):
        # The wiring gate reads the ambient environment, so state it explicitly
        # instead of depending on whoever launched the suite.
        with patch.dict(os.environ, self.env, clear=True):
            port = wiring.port_from_profile(str(self.profile), self.root)
        if catalogue is not None:
            port._catalogue = catalogue
        return port

    def spawn(self, *cmd, stdin=subprocess.DEVNULL):
        process = subprocess.Popen(list(cmd), env=self.env, stdin=stdin,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def cleanup():
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
        self.addCleanup(cleanup)
        return process

    def cli(self, *args, timeout=30):
        return subprocess.run(CLI + list(args), env=self.env, capture_output=True,
                              text=True, timeout=timeout)

    def serve(self):
        return self.spawn(*CLI, "serve", "--port", "broker",
                          "--port-profile", str(self.profile))

    def expire(self):
        self.c.execute("UPDATE plans SET lease_expires_at=0")
        self.c.commit()

    def crash(self, point):
        process = self.spawn(sys.executable, "-I", "-B", PROBE, str(self.profile),
                             self.db, point)
        self.assertEqual(process.wait(timeout=30), 71)

    def events(self, key, name):
        return [row for row in store.events(self.c, key) if row["event"] == name]

    # -- trusted launch evidence -----------------------------------------
    def test_local_profile_records_verified_launch_and_outcome_facts(self):
        port = self.port()
        key = sup.submit(self.c, "ok", 300, 5000)
        self.assertTrue(sup.sweep(self.c, port=port))
        record = sup.status(self.c, key, port)

        self.assertEqual((record["status"], record["used"], record["reserved"]),
                         ("COMPLETED", 1, 0))
        self.assertEqual(record["confirmation"]["verified"], True)
        self.assertEqual(record["confirmation"]["tier"], ports.TIER_LOCAL_BROKER)
        self.assertEqual(record["terminal"]["tier"], ports.TIER_LOCAL_BROKER)
        self.assertNotEqual(record["terminal"]["tier"], ports.TIER_BROKER)
        self.assertEqual(len(record["outcome_fact_sha256"]), 64)
        self.assertTrue(record["terminal"]["tree_empty"])
        # The host's own journal must hold both signed facts for this launch.
        self.assertEqual(record["host"]["state"], "SUCCEEDED")
        self.assertEqual(record["host"]["launch_id"], record["launch_id"])
        self.assertEqual(set(record["host"]["facts"]),
                         {"resume_permit", "launch_fact", "outcome_fact"})
        for name in (sup.PREPARED, sup.PERMIT, "LAUNCH_CONFIRMED", "B06_TERMINAL"):
            self.assertEqual(len(self.events(key, name)), 1, name)
        self.assertFalse(port.report["appcontainer"])
        self.assertFalse(port.report["support_real_mode"])

    def test_unverified_launch_fact_is_never_success(self):
        port = self.port()
        foreign = fixture.LocalKey.load_or_create(
            Path(self.root) / "broker" / "foreign-host.pem", "host")
        now = int(time.time())
        from agenthub_host.keys import TrustCatalogue
        port._catalogue = TrustCatalogue([foreign.trust_record(
            not_before=now - 60, not_after=now + 86400)])
        key = sup.submit(self.c, "forged", 8000, 20000)
        sup.sweep(self.c, port=port)
        record = sup.status(self.c, key, port)

        self.assertEqual(record["status"], "UNKNOWN")
        self.assertTrue(record["uncertain"])
        self.assertEqual((record["used"], record["reserved"]), (0, 1),
                         "an unproven start keeps its reservation; no refund")
        self.assertIsNone(record["confirmation"], "an unverified fact must not confirm")
        self.assertEqual(len(self.events(key, sup.PORT_REFUSED)), 1)
        self.assertIn("reason_code", record["refused"])
        self.assertTrue(record["terminal"]["tree_empty"])
        root = record["gate"]
        self.assertIn(process_state(root), ("EXITED", "GONE", "PID_REUSED"))
        self.assertEqual(store.get_step(self.c, key, sup.STEP)["status"], "UNCERTAIN")

    def test_host_journals_the_timeout_the_ledger_records(self):
        port = self.port()
        key = sup.submit(self.c, "slow", 5000, 700, "tree")
        sup.sweep(self.c, port=port)
        record = sup.status(self.c, key, port)
        self.assertEqual(record["status"], "TIMEOUT")
        self.assertTrue(record["terminal"]["tree_empty"])
        self.assertEqual(record["terminal"]["fact_verified"], True)
        self.assertEqual(record["terminal"]["reason_code"], None)
        self.assertEqual(record["host"]["state"], "TIMEOUT")
        self.assertIn("outcome_fact", record["host"]["facts"])

    def test_leader_exit_leaves_an_independent_supervisor(self):
        service = self.serve()
        # The submitting "leader" is a separate process that exits immediately.
        out = self.cli("submit", "lead", "--delay-ms", "2500")
        self.assertEqual(out.returncode, 0, out.stderr)
        key = json.loads(out.stdout)["plan_id"]
        read = lambda: sup.status(self.c, key)
        until(lambda: read()["root_process"] == "ALIVE")
        first = read()
        self.assertEqual(first["status"], "RUNNING")
        until(lambda: read()["expires"] > first["expires"])
        until(lambda: read()["status"] == "COMPLETED")
        self.assertEqual(read()["used"], 1)
        self.assertIsNone(service.poll(), "the supervisor must outlive the leader")

    def test_two_supervisors_compete_for_one_launch(self):
        key = sup.submit(self.c, "race", 1200, 8000)
        peers = [self.spawn(*CLI, "once", "--port", "broker",
                            "--port-profile", str(self.profile)) for _ in range(2)]
        self.assertEqual([peer.wait(timeout=40) for peer in peers], [0, 0])
        for name in (sup.PREPARED, sup.PERMIT, "LAUNCH_CONFIRMED", "B06_TERMINAL"):
            self.assertEqual(len(self.events(key, name)), 1, name)
        values = [row["event"] for row in store.events(self.c, key)]
        self.assertIn("LAUNCH_CONFIRMED", values)
        self.assertEqual(values[-1], "PLAN_LEASE_RELEASED")
        self.assertIn("PLAN_STATUS", values)
        record = sup.status(self.c, key)
        self.assertEqual((record["status"], record["used"]), ("COMPLETED", 1))
        self.assertFalse(sup.sweep(self.c, port=self.port()))

    def test_cancel_terminates_the_process_tree(self):
        key = sup.submit(self.c, "tree", 15000, 20000, "tree")
        self.serve()
        read = lambda: sup.status(self.c, key)
        until(lambda: read()["phase"] == "CONFIRMED")
        root = read()["gate"]
        from agenthub_host.windows import _native
        api = _native()
        self.assertEqual(process_state(root), "ALIVE")
        child_pid = until(lambda: api.live_descendants(root["pid"]))[0]
        handle = api.kernel32.OpenProcess(api.PROCESS_QUERY_LIMITED_INFORMATION, False, child_pid)
        self.assertTrue(handle)
        try:
            child = dict(pid=child_pid,
                         creation_ticks=api.measure_process(handle)["creation_ticks"])
        finally:
            api.kernel32.CloseHandle(handle)
        self.assertEqual(process_state(child), "ALIVE")

        self.assertEqual(self.cli("cancel", "tree").returncode, 0)
        until(lambda: read()["status"] == "CANCELLED")
        record = read()
        self.assertTrue(record["terminal"]["tree_empty"])
        self.assertEqual(record["used"], 1)
        for identity in (root, child):
            until(lambda: process_state(identity) in ("EXITED", "GONE", "PID_REUSED"))

    def test_supervisor_kill_and_restart_reports_uncertain(self):
        key = sup.submit(self.c, "restart", 20000, 25000, "tree")
        service = self.serve()
        read = lambda: sup.status(self.c, key)
        until(lambda: read()["phase"] == "CONFIRMED")
        root = read()["gate"]
        from agenthub_host.windows import _native
        api = _native()
        child_pid = until(lambda: api.live_descendants(root["pid"]))[0]

        service.kill()
        service.wait(timeout=10)
        # kill-on-close Job: the tree must die with the supervisor.
        for identity in (root, dict(pid=child_pid,
                                    creation_ticks=root["creation_ticks"])):
            if identity is root:
                until(lambda: process_state(root) in ("EXITED", "GONE", "PID_REUSED"))
        until(lambda: not api.live_descendants(child_pid))

        self.assertEqual(self.cli("cancel", "restart").returncode, 0)
        self.serve()
        until(lambda: store.get_plan(self.c, key)["status"] == store.QUARANTINED_PLAN_STATUS)
        record = sup.status(self.c, key, self.port())
        self.assertEqual((record["status"], record["used"], record["reserved"]),
                         ("UNCERTAIN", 1, 0))
        self.assertTrue(record["cancel_requested"])
        # Host evidence survives the supervisor: launch fact, no outcome fact.
        self.assertEqual(record["host"]["state"], "RUNNING")
        self.assertIn("launch_fact", record["host"]["facts"])
        self.assertNotIn("outcome_fact", record["host"]["facts"])
        self.assertEqual(sup.evidence(self.c, key, self.port())["proposed_started"], True)

    def test_crash_before_start_needs_manual_settlement(self):
        key = sup.submit(self.c, "ack", 5000, 8000)
        self.crash("permit")
        self.expire()
        port = self.port()
        self.assertFalse(sup.sweep(self.c, port=port))
        record = sup.status(self.c, key, port)
        self.assertEqual((record["status"], record["reserved"], record["used"]),
                         ("UNCERTAIN", 1, 0))
        self.assertEqual(record["host"]["state"], "PREPARED")
        proposal = sup.evidence(self.c, key, port)
        self.assertIsNone(proposal["proposed_started"],
                          "no launch fact and no NOT_STARTED record: human decides")
        # The operator settles from the host evidence, never from a dead PID.
        store.reconcile_launch_budget(
            self.c, key, sup.STEP, attempt_id=record["attempt_id"],
            run_id=record["run_id"], started=False, by="d04-operator",
            reason="suspended child never resumed", evidence=proposal["evidence"])
        budget = store.budget_report(self.c, key)
        self.assertEqual((budget["used"], budget["reserved"]), (0, 0))
        with self.assertRaises(store.PlanStateError):
            store.reconcile_launch_budget(
                self.c, key, sup.STEP, attempt_id=record["attempt_id"],
                run_id=record["run_id"], started=False, by="d04-operator",
                reason="replay", evidence=proposal["evidence"])

    def test_quarantined_plan_refuses_a_fresh_executor(self):
        key = sup.submit(self.c, "quarantine", 5000, 8000)
        self.crash("permit")
        self.expire()
        self.assertFalse(sup.sweep(self.c, port=self.port()))
        self.assertEqual(store.get_plan(self.c, key)["status"],
                         store.QUARANTINED_PLAN_STATUS)
        launched = len(self.events(key, sup.PREPARED))
        # A new generation and a new process both refuse to claim it.
        self.assertFalse(sup.sweep(self.c, port=self.port()))
        peer = self.spawn(*CLI, "once", "--port", "broker",
                          "--port-profile", str(self.profile))
        self.assertEqual(peer.wait(timeout=30), 0)
        self.assertEqual(len(self.events(key, sup.PREPARED)), launched)
        self.assertEqual(store.get_plan(self.c, key)["status"],
                         store.QUARANTINED_PLAN_STATUS)
        self.assertEqual(store.get_step(self.c, key, sup.STEP)["status"], "UNCERTAIN")

    def test_port_refuses_foreign_handles_and_cross_run_requests(self):
        port = self.port()
        prepared = ports.Prepared(
            ports.LaunchScope("b06-x", sup.STEP, "run-a", "attempt-a", 1),
            launch_id="prod-foreign", pid=os.getpid(), creation_ticks="1",
            observation={}, control={}, source="test", tier=ports.TIER_LOCAL_BROKER,
            port_name="host-broker")
        with self.assertRaises(ports.PortError) as caught:
            port.start(prepared)
        self.assertEqual(caught.exception.code, "STALE_EXECUTOR_REFUSED")

        mismatched = ports.BrokerPort(
            SimpleNamespace(service_instance="svc"),
            request_for=lambda scope, spec: {"plan_id": "b06-x", "step_id": sup.STEP,
                                             "run_id": "another-run",
                                             "attempt_id": "attempt-a"})
        scope = ports.LaunchScope("b06-x", sup.STEP, "run-a", "attempt-a", 1)
        with self.assertRaises(ports.PortError) as caught:
            mismatched.prepare(scope, dict(request="x", delay_ms=1, timeout_ms=1000,
                                           mode="ok"))
        self.assertEqual(caught.exception.code, "REQUEST_SCOPE_MISMATCH")

    def test_production_profile_fails_closed(self):
        production = Path(self.root) / "production.json"
        production.write_text(json.dumps({
            "schema": "agenthub.supervisor-port-profile/1", "mode": "production",
            "host_key_name": "not-provisioned-in-this-test",
        }))
        with self.assertRaises(wiring.WiringBlocked) as caught:
            wiring.port_from_profile(str(production), self.root)
        blockers = set(caught.exception.blockers)
        for expected in ("AUTHORITY_GRANT_CHANNEL_NOT_DEPLOYED",
                         "EXECUTOR_TOKEN_PROVIDER_NOT_DEPLOYED",
                         "DISPATCH_CHANNEL_NOT_DEPLOYED",
                         "SERVICE_IDENTITY_NOT_INSTALLED",
                         "DEPLOYMENT_NOT_PINNED",
                         "SECURITY_POLICY_NOT_PINNED"):
            self.assertIn(expected, blockers)
        out = self.cli("once", "--port", "broker", "--port-profile", str(production))
        self.assertEqual(out.returncode, 3)
        document = json.loads(out.stdout)
        self.assertEqual(document["status"], "BLOCKED")
        self.assertIn("AUTHORITY_GRANT_CHANNEL_NOT_DEPLOYED", document["blockers"])
        # No plan was started, so a blocked host cannot look idle-but-healthy.
        self.assertFalse(store.events(self.c, "b06-nothing"))

    def test_local_profile_requires_an_isolated_test_root(self):
        with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "production"}):
            with self.assertRaises(wiring.WiringBlocked) as caught:
                wiring.local_test_port(self.root)
        self.assertEqual(caught.exception.blockers,
                         ["LOCAL_PROFILE_REQUIRES_ISOLATED_TEST_ROOT"])
        out = self.cli("once", "--port", "broker", "--port-profile",
                       str(Path(self.root) / "missing.json"))
        self.assertEqual(out.returncode, 3)
        self.assertEqual(json.loads(out.stdout)["status"], "BLOCKED")

    def test_fixture_port_remains_the_default(self):
        key = sup.submit(self.c, "default", 200, 5000)
        self.assertTrue(sup.sweep(self.c))
        record = sup.status(self.c, key)
        self.assertEqual((record["status"], record["prepared"]["tier"]),
                         ("COMPLETED", ports.TIER_FIXTURE))


if __name__ == "__main__":
    unittest.main()