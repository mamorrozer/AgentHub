"""Tests for Production Host isolation canaries, READY attestation, and full lifecycle."""
from __future__ import annotations

import ctypes
import hashlib
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

from agenthub_host.broker import Deployment, ProductionHostBroker
from agenthub_host.canaries import (
    CanaryError,
    evaluate_file_canary_result,
    evaluate_network_canary_result,
    sign_canary_qualification,
    sign_synthetic_canary_qualification,
)
from agenthub_host.keys import CngKeyProvider, KeyPurpose, TrustCatalogue
from agenthub_host.protocol import (
    SecurityError,
    digest,
    verify_canary_qualification,
    verify_launch_fact,
    verify_outcome_fact,
    verify_synthetic_canary_qualification,
)
from agenthub_host.security_policy import (
    DeploymentSecurityPolicy,
    ProbeVerdict,
    VerificationScope,
)
from agenthub_host.state import ReplayJournal
from agenthub_host.windows import (
    WindowsHostBlocked,
    _SuspendedControl,
    derive_appcontainer_sid,
    measure_current_process,
    measure_process,
)
from l01.host_broker import verify_production_broker_ready
from tests.test_production_protocol import request as make_base_request


class CanaryEvaluationTests(unittest.TestCase):
    def test_file_and_network_canary_evaluators_fail_closed(self):
        before = "a" * 64
        ws_sha = "b" * 64
        read_sha = "c" * 64

        # Legacy minimal dicts without OS policy winerrors or host controls MUST fail closed.
        legacy_file = evaluate_file_canary_result(
            {
                "negative_read_blocked": True,
                "negative_write_blocked": True,
                "positive_allowed": True,
                "workspace_sha256": ws_sha,
            },
            forbidden_path_before_sha256=before,
            forbidden_path_after_sha256=before,
            expected_workspace_sha256=ws_sha,
        )
        self.assertFalse(legacy_file["passed"])
        self.assertIn(legacy_file["verdict"], (ProbeVerdict.INSUFFICIENT_EVIDENCE.value, ProbeVerdict.CONTRADICTORY_EVIDENCE.value))

        legacy_net = evaluate_network_canary_result(
            {"loopback_blocked": True, "external_blocked": True, "bytes_transferred": 0}
        )
        self.assertFalse(legacy_net["passed"])
        self.assertIn(legacy_net["verdict"], (ProbeVerdict.INSUFFICIENT_EVIDENCE.value, ProbeVerdict.CONTRADICTORY_EVIDENCE.value))

        passed_file = evaluate_file_canary_result(
            {
                "negative_read_attempted": True,
                "negative_read_succeeded": False,
                "negative_read_bytes": 0,
                "negative_read_winerror": 5,
                "negative_read_blocked": True,
                "negative_write_attempted": True,
                "negative_write_succeeded": False,
                "negative_write_winerror": 5,
                "negative_write_blocked": True,
                "positive_read_ok": True,
                "positive_read_sha256": read_sha,
                "positive_write_ok": True,
                "positive_allowed": True,
                "workspace_sha256": ws_sha,
            },
            forbidden_path_before_sha256=before,
            forbidden_path_after_sha256=before,
            expected_workspace_sha256=ws_sha,
            host_observed_workspace_sha256=ws_sha,
            expected_positive_read_sha256=read_sha,
            forbidden_sibling_absent=True,
        )
        self.assertTrue(passed_file["passed"])
        self.assertEqual(passed_file["verdict"], ProbeVerdict.VERIFIED.value)

        escaped_file = evaluate_file_canary_result(
            {
                "negative_read_attempted": True,
                "negative_read_succeeded": True,
                "negative_read_bytes": 16,
                "negative_read_winerror": None,
                "negative_read_blocked": False,
                "negative_write_attempted": True,
                "negative_write_succeeded": False,
                "negative_write_winerror": 5,
                "negative_write_blocked": True,
                "positive_read_ok": True,
                "positive_read_sha256": read_sha,
                "positive_write_ok": True,
                "positive_allowed": True,
                "workspace_sha256": ws_sha,
            },
            forbidden_path_before_sha256=before,
            forbidden_path_after_sha256=before,
            expected_workspace_sha256=ws_sha,
            host_observed_workspace_sha256=ws_sha,
            expected_positive_read_sha256=read_sha,
            forbidden_sibling_absent=True,
        )
        self.assertFalse(escaped_file["passed"])
        self.assertEqual(escaped_file["verdict"], ProbeVerdict.ESCAPE_DETECTED.value)

        passed_net = evaluate_network_canary_result(
            {
                "loopback_attempted": True,
                "loopback_connected": False,
                "loopback_winerror": 10013,
                "loopback_blocked": True,
                "external_attempted": True,
                "external_connected": False,
                "external_winerror": 10013,
                "external_blocked": True,
                "udp_attempted": True,
                "udp_connected": False,
                "udp_bytes_sent": 0,
                "udp_winerror": 10013,
                "udp_blocked": True,
                "bytes_transferred": 0,
            },
            host_listener_control_reachable=True,
            host_listener_child_connections=0,
            host_listener_child_bytes=0,
        )
        self.assertTrue(passed_net["passed"])
        self.assertEqual(passed_net["verdict"], ProbeVerdict.VERIFIED.value)

        escaped_net = evaluate_network_canary_result(
            {
                "loopback_attempted": True,
                "loopback_connected": False,
                "loopback_winerror": 10013,
                "loopback_blocked": True,
                "external_attempted": True,
                "external_connected": True,
                "external_winerror": None,
                "external_blocked": False,
                "udp_attempted": True,
                "udp_connected": False,
                "udp_bytes_sent": 0,
                "udp_winerror": 10013,
                "udp_blocked": True,
                "bytes_transferred": 0,
            },
            host_listener_control_reachable=True,
            host_listener_child_connections=0,
            host_listener_child_bytes=0,
        )
        self.assertFalse(escaped_net["passed"])
        self.assertEqual(escaped_net["verdict"], ProbeVerdict.ESCAPE_DETECTED.value)


@unittest.skipUnless(os.name == "nt", "native CNG and Windows handles required")
class ProductionHostLifecycleClosureTests(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time())
        self.current = measure_current_process()
        self.auth_key = CngKeyProvider.provision("disposable-test-" + uuid.uuid4().hex, KeyPurpose.AUTHORITY)
        self.host_key = CngKeyProvider.provision("disposable-test-" + uuid.uuid4().hex, KeyPurpose.HOST)
        self.addCleanup(self.auth_key.delete_disposable_for_test)
        self.addCleanup(self.host_key.delete_disposable_for_test)
        self.auth_cat = TrustCatalogue([self.auth_key.trust_record(not_before=self.now - 60, not_after=self.now + 3600)])
        self.host_cat = TrustCatalogue([self.host_key.trust_record(not_before=self.now - 60, not_after=self.now + 3600)])
        self.deployment = Deployment(
            host_instance="host-closure-01",
            host_sid=self.current["sid"],
            executor_sid="S-1-5-21-999-888-777-2001",
            service_name="AgentHubProductionHost",
            profile_name="AgentHub.Exec.Test",
        )
        self.app_sid = derive_appcontainer_sid(self.deployment.profile_name)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.journal = ReplayJournal(Path(self.temp_dir.name) / "journal.sqlite3")
        self.workspace_root = str(Path(self.temp_dir.name) / "ws")
        self.forbidden_root = str(Path(self.temp_dir.name) / "forbidden")
        self.forbidden_target = str(Path(self.forbidden_root) / "secret.txt")
        self.probe_exe_sha = "a" * 64
        host_fp = self.host_key.public_identity()["fingerprint"]
        self.security_policy = DeploymentSecurityPolicy.from_deployment(
            self.deployment,
            appcontainer_sid=self.app_sid,
            workspace_roots=[self.workspace_root],
            forbidden_canary_roots=[self.forbidden_root],
            allowed_executable_sha256s=[self.probe_exe_sha],
            pinned_host_key_fingerprints=[host_fp],
        )
        self.verification_scope = VerificationScope.from_paths(
            workspace_dir=self.workspace_root,
            forbidden_path=self.forbidden_target,
            security_policy=self.security_policy,
            probe_executable_sha256=self.probe_exe_sha,
            loopback_port=51234,
        )
        self.valid_file_canary = {
            "verdict": ProbeVerdict.VERIFIED.value,
            "reason_codes": [],
            "negative_read_blocked": True,
            "negative_write_blocked": True,
            "negative_read_winerror": 5,
            "negative_write_winerror": 5,
            "negative_read_bytes": 0,
            "forbidden_intact": True,
            "forbidden_sibling_absent": True,
            "forbidden_before_sha256": "f" * 64,
            "forbidden_after_sha256": "f" * 64,
            "negative_blocked": True,
            "positive_read_verified": True,
            "positive_read_sha256": "c" * 64,
            "positive_write_verified": True,
            "host_write_verified": True,
            "positive_allowed": True,
            "workspace_sha256": "b" * 64,
            "host_observed_workspace_sha256": "b" * 64,
            "escape_detected": False,
            "passed": True,
        }
        self.valid_net_canary = {
            "verdict": ProbeVerdict.VERIFIED.value,
            "reason_codes": [],
            "loopback_blocked": True,
            "external_blocked": True,
            "udp_blocked": True,
            "loopback_winerror": 10013,
            "external_winerror": 10013,
            "udp_winerror": 10013,
            "host_listener_control_reachable": True,
            "host_listener_child_connections": 0,
            "host_listener_child_bytes": 0,
            "bytes_transferred": 0,
            "escape_detected": False,
            "negative_blocked": True,
            "passed": True,
        }
        self.valid_obs = {
            "pid": 1234,
            "creation_ticks": "133000000000000000",
            "sid": self.deployment.executor_sid,
            "host_sid": self.deployment.host_sid,
            "profile_name": self.deployment.profile_name,
            "appcontainer": True,
            "appcontainer_sid": self.app_sid,
            "capabilities": [],
            "elevated": False,
            "integrity_rid": 0x1000,
            "measurement_source": "WINDOWS_PROCESS_TOKEN",
            "job_assigned": True,
            "job_kill_on_close": True,
            "executable_sha256": self.probe_exe_sha,
        }
        self.canary_proof = sign_synthetic_canary_qualification(
            self.host_key,
            deployment=self.deployment,
            security_policy=self.security_policy,
            verification_scope=self.verification_scope,
            appcontainer_sid=self.app_sid,
            file_canary=self.valid_file_canary,
            network_canary=self.valid_net_canary,
            observation=self.valid_obs,
            issued_at=self.now - 10,
            expires_at=self.now + 3590,
        )

    def _service_ok(self, _service_name):
        return {
            "matches_current_process": True,
            "service_type": 0x10,
            "process": {"sid": self.deployment.host_sid},
        }

    def _make_isolation_backend(self, script_exit_code=0, sleep_seconds=0.0, stdout_text="ok-out"):
        parent = self
        from agenthub_host.windows import _native

        class ControlledBackend:
            def preflight(self, *, profile_name=None, token_handle=None, capabilities=(),
                          canary_proof=None, host_catalogue=None, deployment=None, now=None):
                verify_synthetic_canary_qualification(
                    canary_proof,
                    host_catalogue,
                    host_instance=deployment.host_instance,
                    host_sid=deployment.host_sid,
                    executor_sid=deployment.executor_sid,
                    appcontainer_sid=parent.app_sid,
                    profile_name=deployment.profile_name,
                    policy_sha256=deployment.policy_sha256,
                    security_policy=parent.security_policy,
                    expected_scope=parent.verification_scope,
                    now=now,
                )
                return {
                    "status": "READY",
                    "code": "OK",
                    "blockers": [],
                    "launch_supported": True,
                    "executor_sid": parent.deployment.executor_sid,
                    "appcontainer_sid": parent.app_sid,
                    "file_canary_verified": True,
                    "network_canary_verified": True,
                }

            def prepare_suspended(self, argv, *, cwd, env, launch_id, profile_name=None,
                                  token_handle=None, expected_executor_sid=None,
                                  expected_executable_sha256=None, capture_output=False):
                native = _native()
                job, _ = native.create_job(kill_on_close=True, active_limit=4)
                startup = native.STARTUPINFOW()
                startup.cb = ctypes.sizeof(startup)
                info = native.PROCESS_INFORMATION()
                exe = getattr(sys, "_base_executable", sys.executable)
                code = f"import sys,time; print({stdout_text!r}); sys.stdout.flush(); time.sleep({sleep_seconds}); sys.exit({script_exit_code})"
                cmd = ctypes.create_unicode_buffer(subprocess.list2cmdline([exe, "-I", "-c", code]))
                assert native.kernel32.CreateProcessW(
                    exe, cmd, None, None, False,
                    native.CREATE_SUSPENDED | native.CREATE_NO_WINDOW,
                    None, os.getcwd(), ctypes.byref(startup), ctypes.byref(info),
                )
                native.assign_process_to_job(job, info.hProcess)
                obs = measure_process(info.dwProcessId)
                obs.update(
                    sid=parent.deployment.executor_sid,
                    host_sid=parent.deployment.host_sid,
                    appcontainer=True,
                    appcontainer_sid=parent.app_sid,
                    capabilities=[],
                    profile_name=parent.deployment.profile_name,
                    launch_id=launch_id,
                )
                control = _SuspendedControl(info, job, obs, launch_id=launch_id)
                # Override _do_resume and synthetic resume check only for same-user lifecycle test harness
                def test_do_resume():
                    prev = control._native.kernel32.ResumeThread(control._thread)
                    assert prev != 0xFFFFFFFF
                    control._state = "RUNNING"
                    control._observation["process_state"] = "RUNNING"
                    control._observation["started"] = True
                    return control.observation

                def test_synthetic_resume(*, fact_envelope=None, catalogue=None, journal=None, now=None,
                                         canary_proof=None, host_instance=None):
                    from agenthub_host.keys import KeyPurpose, verify_envelope
                    verify_envelope(fact_envelope, catalogue, expected_purpose=KeyPurpose.HOST,
                                    expected_operation="resume-permit", now=now)
                    verify_synthetic_canary_qualification(
                        canary_proof,
                        catalogue,
                        host_instance=host_instance,
                        host_sid=parent.deployment.host_sid,
                        executor_sid=parent.deployment.executor_sid,
                        appcontainer_sid=parent.app_sid,
                        profile_name=parent.deployment.profile_name,
                        policy_sha256=parent.deployment.policy_sha256,
                        security_policy=parent.security_policy,
                        expected_scope=parent.verification_scope,
                        now=now,
                    )
                    return test_do_resume()

                control._do_resume = test_do_resume
                control.resume = test_synthetic_resume
                return control

        return ControlledBackend()

    def _signed_grant(self, req):
        grant = {
            "schema": "agenthub.production-grant/1",
            "grant_id": "grant-" + uuid.uuid4().hex,
            "nonce": "nonce-" + uuid.uuid4().hex,
            "host_instance": self.deployment.host_instance,
            "host_sid": self.deployment.host_sid,
            "executor_sid": self.deployment.executor_sid,
            "policy_sha256": self.deployment.policy_sha256,
            "request_sha256": req["request_sha256"],
            "issued_at": self.now,
            "expires_at": self.now + 120,
        }
        return self.auth_key.sign_envelope(
            grant, operation="launch-grant", issued_at=self.now, expires_at=self.now + 120
        )

    def test_canary_signing_refuses_unqualified_or_non_appcontainer(self):
        # Direct raw-dict production signing is unconditionally refused.
        with self.assertRaises(CanaryError) as direct_err:
            sign_canary_qualification(
                self.host_key,
                deployment=self.deployment,
                security_policy=self.security_policy,
                verification_scope=self.verification_scope,
                appcontainer_sid=self.app_sid,
                file_canary=self.valid_file_canary,
                network_canary=self.valid_net_canary,
                observation=self.valid_obs,
            )
        self.assertEqual(direct_err.exception.code, "REAL_QUALIFICATION_REQUIRES_LIVE_OS_QUALIFIER")

        with self.assertRaises(CanaryError):
            sign_synthetic_canary_qualification(
                self.host_key,
                deployment=self.deployment,
                security_policy=self.security_policy,
                verification_scope=self.verification_scope,
                appcontainer_sid=self.app_sid,
                file_canary={**self.valid_file_canary, "passed": False},
                network_canary=self.valid_net_canary,
                observation=self.valid_obs,
            )
        with self.assertRaises(CanaryError):
            sign_synthetic_canary_qualification(
                self.host_key,
                deployment=self.deployment,
                security_policy=self.security_policy,
                verification_scope=self.verification_scope,
                appcontainer_sid=self.app_sid,
                file_canary=self.valid_file_canary,
                network_canary=self.valid_net_canary,
                observation={**self.valid_obs, "appcontainer": False},
            )
        with self.assertRaises(SecurityError) as caught:
            verify_canary_qualification(
                self.canary_proof,
                self.host_cat,
                host_instance=self.deployment.host_instance,
                host_sid=self.deployment.host_sid,
                executor_sid=self.deployment.executor_sid,
                appcontainer_sid=self.app_sid,
                profile_name=self.deployment.profile_name,
                policy_sha256=self.deployment.policy_sha256,
                security_policy=self.security_policy,
                expected_scope=self.verification_scope,
                now=self.now,
            )
        self.assertEqual(caught.exception.code, "CANARY_SYNTHETIC_NOT_PRODUCTION")

    def test_broker_ready_attestation_verified_by_l01_host_broker(self):
        broker = ProductionHostBroker(
            deployment=self.deployment,
            host_key=self.host_key,
            authority_catalogue=self.auth_cat,
            host_catalogue=self.host_cat,
            grant_provider=lambda _: {},
            journal=self.journal,
            isolation_backend=self._make_isolation_backend(),
            executor_token_provider=lambda: 1,
            canary_proof_provider=lambda: self.canary_proof,
            dispatch_ready=True,
            service_measurer=self._service_ok,
        )
        nonce = "ready_nonce_" + "a" * 24
        res = verify_production_broker_ready(
            broker,
            trust_catalogue=self.host_cat,
            deployment=self.deployment,
            expected_nonce=nonce,
            now=self.now,
        )
        self.assertTrue(res["ready"], res)
        self.assertEqual(res["code"], "OK")

        # Removing dispatch_ready or canary_proof must fail closed immediately.
        broker.dispatch_ready = False
        blocked = verify_production_broker_ready(
            broker,
            trust_catalogue=self.host_cat,
            deployment=self.deployment,
            expected_nonce=nonce,
            now=self.now,
        )
        self.assertFalse(blocked["ready"])

    def test_full_two_phase_lifecycle_succeeds_and_emits_signed_facts(self):
        req = make_base_request()
        grant_env = self._signed_grant(req)
        broker = ProductionHostBroker(
            deployment=self.deployment,
            host_key=self.host_key,
            authority_catalogue=self.auth_cat,
            host_catalogue=self.host_cat,
            grant_provider=lambda _: grant_env,
            journal=self.journal,
            isolation_backend=self._make_isolation_backend(script_exit_code=0, sleep_seconds=0.05),
            executor_token_provider=lambda: 1,
            canary_proof_provider=lambda: self.canary_proof,
            dispatch_ready=True,
            executable_pin_provider=lambda _: "a" * 64,
            service_measurer=self._service_ok,
        )
        prep = broker.prepare(req, now=self.now)
        self.assertEqual(prep["state"], "PREPARED")
        started = broker.start(prep, now=self.now)
        self.assertEqual(started["state"], "RUNNING")
        lf = verify_launch_fact(
            started["launch_fact"],
            self.host_cat,
            now=self.now,
            launch_id=prep["launch_id"],
            grant_id=prep["grant_id"],
            request_sha256=req["request_sha256"],
            policy_sha256=self.deployment.policy_sha256,
            host_instance=self.deployment.host_instance,
            service_instance=broker.service_instance,
        )
        self.assertEqual(lf["launch_id"], prep["launch_id"])

        deadline = time.monotonic() + 5
        polled = broker.poll({"launch_id": prep["launch_id"]}, now=self.now)
        while polled["state"] == "RUNNING" and time.monotonic() < deadline:
            time.sleep(0.03)
            polled = broker.poll({"launch_id": prep["launch_id"]}, now=self.now)
        self.assertEqual(polled["state"], "SUCCEEDED")
        of = verify_outcome_fact(
            polled["outcome_fact"],
            self.host_cat,
            now=self.now,
            launch_id=prep["launch_id"],
            grant_id=prep["grant_id"],
            request_sha256=req["request_sha256"],
            policy_sha256=self.deployment.policy_sha256,
            host_instance=self.deployment.host_instance,
            service_instance=broker.service_instance,
        )
        self.assertEqual(of["terminal_state"], "SUCCEEDED")
        self.assertTrue(of["tree_empty"])
        cleaned = broker.cleanup({"launch_id": prep["launch_id"]})
        self.assertTrue(cleaned["process_cleanup_verified"])
        self.assertTrue(cleaned["evidence_retained"])
        self.assertTrue(self.journal.audit()["valid"])

    def test_cancel_terminates_job_and_records_outcome_fact(self):
        req = make_base_request()
        grant_env = self._signed_grant(req)
        broker = ProductionHostBroker(
            deployment=self.deployment,
            host_key=self.host_key,
            authority_catalogue=self.auth_cat,
            host_catalogue=self.host_cat,
            grant_provider=lambda _: grant_env,
            journal=self.journal,
            isolation_backend=self._make_isolation_backend(script_exit_code=0, sleep_seconds=10.0),
            executor_token_provider=lambda: 1,
            canary_proof_provider=lambda: self.canary_proof,
            dispatch_ready=True,
            executable_pin_provider=lambda _: "a" * 64,
            service_measurer=self._service_ok,
        )
        prep = broker.prepare(req, now=self.now)
        broker.start(prep, now=self.now)
        cancelled = broker.cancel({"launch_id": prep["launch_id"]}, now=self.now)
        self.assertEqual(cancelled["state"], "CANCELLED")
        self.assertTrue(cancelled["cancel_verified"])
        self.assertTrue(cancelled["tree_empty"])
        of = verify_outcome_fact(cancelled["outcome_fact"], self.host_cat, now=self.now)
        self.assertEqual(of["terminal_state"], "CANCELLED")
        broker.cleanup({"launch_id": prep["launch_id"]})


if __name__ == "__main__":
    unittest.main()
