"""Broker lifecycle fault injection with disposable controls and journal."""
from __future__ import annotations

from contextlib import closing
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agenthub_host.broker import Deployment, ProductionHostBroker
from agenthub_host.protocol import SecurityError, digest
from agenthub_host.state import ReplayJournal


class FakeSigner:
    purpose = "host"

    def __init__(self, fail_operation=None):
        self.fail_operation = fail_operation

    def sign_envelope(self, payload, *, operation, issued_at, expires_at):
        if operation == self.fail_operation:
            raise RuntimeError("injected signing failure")
        return {"operation": operation, "payload": payload,
                "issued_at": issued_at, "expires_at": expires_at,
                "signature": "synthetic-only"}


class FakeControl:
    def __init__(self, *, status=None, cancel_result=None, poll_error=None):
        self.status = status or {"process_exited": False, "tree_empty": False,
                                 "active_processes": 1, "exit_code": None}
        self.cancel_result = cancel_result or {"process_exited": True, "tree_empty": True,
                                               "active_processes": 0, "exit_code": 7}
        self.poll_error = poll_error
        self.cancel_calls = []
        self.closed = False

    def poll(self):
        if self.poll_error:
            raise self.poll_error
        return dict(self.status)

    def cancel(self, reason):
        self.cancel_calls.append(reason)
        return dict(self.cancel_result)

    def collect_output(self):
        return {"stdout_bytes": 0, "stderr_bytes": 0,
                "stdout_sha256": "0" * 64, "stderr_sha256": "0" * 64}

    def close(self):
        self.closed = True


class ProductionBrokerReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "journal.sqlite3"
        self.journal = ReplayJournal(self.path)
        self.deployment = Deployment(
            host_instance="synthetic-host", host_sid="S-1-5-21-1-2-3-1001",
            executor_sid="S-1-5-21-1-2-3-1002",
            service_name="SyntheticService", profile_name="synthetic-profile",
        )

    def make_running(self, *, signer=None, control=None, timeout=1.0, started=None):
        signer = signer or FakeSigner()
        control = control or FakeControl()
        broker = ProductionHostBroker(
            deployment=self.deployment, host_key=signer, journal=self.journal,
        )
        broker.service_instance = "service-live"
        self.journal.consume("grant-1", "grant-nonce-1", "a" * 64, "launch-1", "service-live")
        self.journal.transition("launch-1", "PREPARING", expected_state="CONSUMED")
        permit = {"operation": "resume-permit", "payload": {}, "signature": "p"}
        self.journal.transition("launch-1", "PREPARED", expected_state="PREPARING",
                                fact_name="resume_permit", fact_envelope=permit)
        self.journal.transition("launch-1", "STARTING", expected_state="PREPARED")
        launch_fact = {"operation": "launch-fact", "payload": {}, "signature": "l"}
        self.journal.transition("launch-1", "RUNNING", expected_state="STARTING",
                                fact_name="launch_fact", fact_envelope=launch_fact)
        broker._active["launch-1"] = {
            "launch_id": "launch-1", "grant_id": "grant-1",
            "request_sha256": "a" * 64, "timeout_seconds": timeout,
            "control": control, "permit": permit, "state": "RUNNING",
            "started_monotonic": time.monotonic() if started is None else started,
            "launch_fact": launch_fact, "outcome_fact": None,
            "security_policy_sha256": "b" * 64, "qualification_id": "q-1",
            "scope_sha256": "c" * 64,
        }
        return broker, control

    def test_timeout_checks_job_after_root_exited_and_persists_outcome(self):
        control = FakeControl(status={"process_exited": True, "tree_empty": False,
                                     "active_processes": 1, "exit_code": 0})
        broker, control = self.make_running(control=control, timeout=0.01,
                                             started=time.monotonic() - 1)
        result = broker.poll({"launch_id": "launch-1"},
                             service_instance=broker.service_instance, now=100)
        self.assertEqual(result["state"], "TIMEOUT")
        self.assertEqual(control.cancel_calls, ["TIMEOUT"])
        self.assertTrue(result["tree_empty"])
        self.assertEqual(self.journal.get("launch-1")["state"], "TIMEOUT")
        self.assertIn("outcome_fact", self.journal.get_facts("launch-1"))

    def test_cleanup_failure_after_timeout_leaves_unknown_without_outcome(self):
        control = FakeControl(
            status={"process_exited": True, "tree_empty": False,
                    "active_processes": 1, "exit_code": 0},
            cancel_result={"process_exited": True, "tree_empty": False,
                           "active_processes": 1, "exit_code": 0},
        )
        broker, _ = self.make_running(control=control, timeout=0.01,
                                      started=time.monotonic() - 1)
        result = broker.poll({"launch_id": "launch-1"},
                             service_instance=broker.service_instance, now=100)
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertFalse(result["retry_permitted"])
        self.assertEqual(self.journal.get("launch-1")["state"], "UNKNOWN")
        self.assertNotIn("outcome_fact", self.journal.get_facts("launch-1"))

    def test_root_exit_with_live_child_is_not_reported_terminal_before_deadline(self):
        control = FakeControl(status={"process_exited": True, "tree_empty": False,
                                     "active_processes": 1, "exit_code": 0})
        broker, _ = self.make_running(control=control, timeout=60)
        result = broker.poll({"launch_id": "launch-1"},
                             service_instance=broker.service_instance, now=100)
        self.assertEqual(result["state"], "RUNNING")
        self.assertFalse(control.cancel_calls)
        self.assertEqual(self.journal.get("launch-1")["state"], "RUNNING")

    def test_outcome_signing_failure_marks_unknown_before_any_terminal_fact(self):
        broker, _ = self.make_running(
            signer=FakeSigner(fail_operation="outcome-fact"),
            control=FakeControl(status={"process_exited": True, "tree_empty": True,
                                        "active_processes": 0, "exit_code": 0}),
        )
        result = broker.poll({"launch_id": "launch-1"},
                             service_instance=broker.service_instance, now=100)
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(self.journal.get("launch-1")["state"], "UNKNOWN")
        self.assertNotIn("outcome_fact", self.journal.get_facts("launch-1"))

    def test_outcome_storage_failure_rolls_back_terminal_and_records_unknown(self):
        control = FakeControl(status={"process_exited": True, "tree_empty": True,
                                     "active_processes": 0, "exit_code": 0})
        broker, _ = self.make_running(control=control)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER fail_success BEFORE INSERT ON events
                          WHEN json_extract(NEW.payload, '$.state')='SUCCEEDED'
                          BEGIN SELECT RAISE(ABORT, 'injected outcome write failure'); END""")
            db.commit()
        result = broker.poll({"launch_id": "launch-1"},
                             service_instance=broker.service_instance, now=100)
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(self.journal.get("launch-1")["state"], "UNKNOWN")
        self.assertNotIn("outcome_fact", self.journal.get_facts("launch-1"))
        self.assertTrue(self.journal.audit()["valid"])

    def test_poll_failure_does_not_auto_retry_or_claim_process_exit(self):
        control = FakeControl(poll_error=OSError("injected WaitForSingleObject failure"))
        broker, _ = self.make_running(control=control)
        result = broker.poll({"launch_id": "launch-1"},
                             service_instance=broker.service_instance, now=100)
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertFalse(result["retry_permitted"])
        self.assertFalse(control.cancel_calls)

    def test_service_instance_is_mandatory_and_exact(self):
        broker, _ = self.make_running()
        for value, code in ((None, "SERVICE_INSTANCE_REQUIRED"),
                            ("stale", "SERVICE_INSTANCE_MISMATCH")):
            with self.subTest(value=value), self.assertRaises(SecurityError) as caught:
                broker.poll({"launch_id": "launch-1"}, service_instance=value)
            self.assertEqual(caught.exception.code, code)

    def test_missing_production_provider_dependencies_are_doctor_blockers(self):
        broker = ProductionHostBroker(
            deployment=self.deployment,
            journal=self.journal,
            process_measurer=lambda: {"sid": self.deployment.host_sid},
            service_measurer=lambda _name: {
                "matches_current_process": True, "service_type": 0x10,
                "process": {"sid": self.deployment.host_sid},
            },
        )
        report = broker.doctor(now=100)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("AUTHORITY_CHANNEL_NOT_CONFIGURED", report["blockers"])
        self.assertIn("EXECUTOR_TOKEN_PROVIDER_NOT_CONFIGURED", report["blockers"])
        self.assertIn("EXECUTABLE_PIN_PROVIDER_NOT_CONFIGURED", report["blockers"])
        self.assertFalse(broker.supports_real_mode)

    def test_token_release_failure_after_prepare_kills_suspended_job_and_blocks_permit(self):
        class BrokenTokenContext:
            def __enter__(self):
                return object()
            def __exit__(self, *_args):
                raise RuntimeError("injected token release failure")

        class Control:
            observation = {"pid": 123, "state": "SUSPENDED"}
            def __init__(self):
                self.closed = False
            def cancel(self, _reason):
                return {"process_exited": True, "tree_empty": True}
            def close(self):
                self.closed = True

        proof = {"synthetic": True}
        class Policy:
            security_policy_sha256 = "b" * 64
            appcontainer_sid = "S-1-15-2-1"
            allowed_executable_sha256s = ("e" * 64,)
            def resolve_workspace_root(self, path):
                return path
            def matches_deployment(self, _deployment):
                return True
        class Scope:
            def to_dict(self):
                return {"synthetic": True}
        policy, scope = Policy(), Scope()
        control = Control()
        broker = ProductionHostBroker(
            deployment=self.deployment,
            host_key=FakeSigner(),
            authority_catalogue=object(),
            grant_provider=lambda _request_sha: object(),
            journal=self.journal,
            executor_token_provider=BrokenTokenContext,
            executable_pin_provider=lambda _path: "e" * 64,
            canary_proof_provider=lambda: proof,
            dispatch_ready=True,
            security_policy=policy,
            expected_scope=scope,
            isolation_backend=SimpleNamespace(prepare_suspended=lambda *_args, **_kwargs: control),
        )
        broker.doctor = lambda **_kwargs: {
            "status": "READY",
            "observations": {
                "qualification": {"production_eligible": True,
                                  "evidence_tier": "REAL_OS_VERIFIED",
                                  "qualification_id": "synthetic-q"},
                "canary_proof_sha256": digest(proof),
            },
        }
        request = {"argv": ["python"], "cwd": "C:\\synthetic", "env": {},
                   "timeout_seconds": 5}
        with patch("agenthub_host.broker.validate_request", return_value="a" * 64), \
             patch("agenthub_host.broker.DeploymentSecurityPolicy", Policy), \
             patch("agenthub_host.broker.VerificationScope", Scope), \
             patch("agenthub_host.broker.verify_envelope", return_value={}), \
             patch("agenthub_host.broker.verify_grant", return_value={
                 "grant_id": "grant-release-fail", "nonce": "nonce-release-fail"}):
            with self.assertRaisesRegex(RuntimeError, "token release failure"):
                broker.prepare(request, service_instance=broker.service_instance, now=100)
        self.assertTrue(control.closed)
        with closing(sqlite3.connect(self.path)) as db:
            (launch_id,) = db.execute("SELECT launch_id FROM launches").fetchone()
        self.assertEqual(self.journal.get(launch_id)["state"], "NOT_STARTED")

    def test_token_release_failure_after_resume_forces_unknown_and_terminates_tree(self):
        class BrokenTokenContext:
            def __enter__(self):
                return object()
            def __exit__(self, *_args):
                raise RuntimeError("injected executor token release failure")

        class RunningControl(FakeControl):
            observation = {"pid": 456, "state": "RUNNING"}
            def resume(self, **_kwargs):
                return dict(self.observation)

        proof = {"synthetic": True}
        policy = SimpleNamespace(security_policy_sha256="b" * 64)
        scope = SimpleNamespace(to_dict=lambda: {"scope": "synthetic"})
        control = RunningControl()
        broker = ProductionHostBroker(
            deployment=self.deployment, host_key=FakeSigner(), journal=self.journal,
            executor_token_provider=BrokenTokenContext, canary_proof_provider=lambda: proof,
            security_policy=policy, expected_scope=scope,
        )
        broker.service_instance = "service-live"
        launch_id = "launch-token-release"
        permit = {"operation": "resume-permit", "payload": {"launch_id": launch_id},
                  "signature": "synthetic-only"}
        self.journal.consume("grant-token-release", "nonce-token-release", "a" * 64,
                             launch_id, broker.service_instance)
        self.journal.transition(launch_id, "PREPARING", expected_state="CONSUMED")
        self.journal.transition(launch_id, "PREPARED", expected_state="PREPARING",
                                fact_name="resume_permit", fact_envelope=permit)
        scope_sha = digest(scope.to_dict())
        broker._active[launch_id] = {
            "launch_id": launch_id, "grant_id": "grant-token-release",
            "request_sha256": "a" * 64, "timeout_seconds": 30.0,
            "control": control, "permit": permit, "permit_sha256": digest(permit),
            "state": "PREPARED", "started_monotonic": None,
            "launch_fact": None, "outcome_fact": None,
            "canary_proof_sha256": digest(proof), "qualification_id": "synthetic-q",
            "security_policy_sha256": policy.security_policy_sha256,
            "scope_sha256": scope_sha,
        }
        broker.doctor = lambda **_kwargs: {
            "status": "READY",
            "observations": {
                "qualification": {"production_eligible": True,
                                  "evidence_tier": "REAL_OS_VERIFIED",
                                  "qualification_id": "synthetic-q"},
                "canary_proof_sha256": digest(proof),
            },
        }
        prepared = {"launch_id": launch_id, "service_instance": broker.service_instance,
                    "resume_permit": permit}
        with self.assertRaisesRegex(RuntimeError, "executor token release failure"):
            broker.start(prepared, service_instance=broker.service_instance, now=100)
        self.assertEqual(control.cancel_calls, ["START_FAILURE"])
        self.assertEqual(broker._active[launch_id]["state"], "UNKNOWN")
        self.assertEqual(self.journal.get(launch_id)["state"], "UNKNOWN")
        self.assertIn("launch_fact", self.journal.get_facts(launch_id))
        self.assertNotIn("outcome_fact", self.journal.get_facts(launch_id))


    def test_timeout_kills_job_even_when_cancelling_transition_fails(self):
        control = FakeControl()
        broker, control = self.make_running(
            control=control, timeout=0.01, started=time.monotonic() - 1
        )
        original_transition = self.journal.transition

        def fail_cancelling_transition(launch_id, state, **kwargs):
            if state == "CANCELLING":
                raise RuntimeError("injected CANCELLING journal failure")
            return original_transition(launch_id, state, **kwargs)

        with patch.object(
            self.journal, "transition", side_effect=fail_cancelling_transition
        ):
            result = broker.poll(
                {"launch_id": "launch-1"},
                service_instance=broker.service_instance, now=100,
            )

        self.assertEqual(control.cancel_calls, ["TIMEOUT"])
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertTrue(result["cancel_verified"])
        self.assertTrue(result["tree_empty"])
        self.assertEqual(
            result["reason_code"], "CANCELLING_STATE_PERSISTENCE_FAILED"
        )
        self.assertFalse(result["retry_permitted"])
        self.assertEqual(self.journal.get("launch-1")["state"], "UNKNOWN")
if __name__ == "__main__":
    unittest.main()
