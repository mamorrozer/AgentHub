"""Deterministic security qualification test matrix for Production Host isolation boundary.

Tests in this suite cover:
- A. Network canary error discrimination (OS policy denial vs ordinary failures, live loopback listener).
- B. File canary positive/negative controls and independent host-side verification.
- C. DeploymentSecurityPolicy & VerificationScope binding and drift detection.
- D. Signature, trust, lifetime, and anti-downgrade (REAL CNG P-256 keys; synthetic vs production).
- E. Deployment prerequisites and IsolationCanaryQualifier fail-closed behavior.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

from agenthub_host.broker import Deployment, ProductionHostBroker
from agenthub_host.canaries import (
    CanaryError,
    IsolationCanaryQualifier,
    LoopbackCanaryListener,
    build_file_canary_probe_spec,
    build_network_canary_probe,
    evaluate_file_canary_result,
    evaluate_network_canary_result,
    sign_canary_qualification,
    sign_synthetic_canary_qualification,
)
from agenthub_host.keys import CngKeyProvider, KeyPurpose, TrustCatalogue, VerificationError
from agenthub_host.protocol import (
    CANARY_QUALIFICATION_SCHEMA,
    LEGACY_CANARY_QUALIFICATION_SCHEMA,
    SecurityError,
    verify_canary_qualification,
    verify_synthetic_canary_qualification,
)
from agenthub_host.security_policy import (
    CanaryQualificationGate,
    DeploymentSecurityPolicy,
    EvidenceTier,
    ProbeVerdict,
    QualificationStatus,
    VerificationScope,
    classify_file_denial,
    classify_network_denial,
)
from agenthub_host.windows import derive_appcontainer_sid, measure_current_process


class NetworkCanaryDiscriminationTests(unittest.TestCase):
    def _base_net_probe(self, **overrides):
        base = {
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
        }
        base.update(overrides)
        return base

    def test_wsaeacces_with_host_listener_control_passes(self):
        res = evaluate_network_canary_result(
            self._base_net_probe(),
            host_listener_control_reachable=True,
            host_listener_child_connections=0,
            host_listener_child_bytes=0,
        )
        self.assertTrue(res["passed"])
        self.assertEqual(res["verdict"], ProbeVerdict.VERIFIED.value)

    def test_ordinary_network_failures_are_insufficient_evidence(self):
        for winerr, err_type in (
            (10061, "ConnectionRefusedError"),
            (10060, "TimeoutError"),
            (10051, "OSError"),
            (10065, "OSError"),
            (None, "TimeoutError"),
        ):
            with self.subTest(winerr=winerr, err_type=err_type):
                res = evaluate_network_canary_result(
                    self._base_net_probe(
                        loopback_winerror=winerr,
                        loopback_error_type=err_type,
                        loopback_blocked=False,
                    ),
                    host_listener_control_reachable=True,
                    host_listener_child_connections=0,
                    host_listener_child_bytes=0,
                )
                self.assertFalse(res["passed"])
                self.assertEqual(res["verdict"], ProbeVerdict.INSUFFICIENT_EVIDENCE.value)

    def test_host_listener_unreachable_is_env_anomaly(self):
        res = evaluate_network_canary_result(
            self._base_net_probe(),
            host_listener_control_reachable=False,
            host_listener_child_connections=0,
            host_listener_child_bytes=0,
        )
        self.assertFalse(res["passed"])
        self.assertEqual(res["verdict"], ProbeVerdict.ENV_ANOMALY.value)

    def test_host_listener_child_connection_proves_escape_even_if_probe_lies(self):
        res = evaluate_network_canary_result(
            self._base_net_probe(),
            host_listener_control_reachable=True,
            host_listener_child_connections=1,
            host_listener_child_bytes=0,
        )
        self.assertFalse(res["passed"])
        self.assertEqual(res["verdict"], ProbeVerdict.ESCAPE_DETECTED.value)

    def test_udp_escape_and_bool_bytes_transferred_rejected(self):
        udp_escape = evaluate_network_canary_result(
            self._base_net_probe(
                udp_connected=True,
                udp_bytes_sent=12,
                udp_winerror=None,
                udp_blocked=False,
                bytes_transferred=12,
            ),
            host_listener_control_reachable=True,
            host_listener_child_connections=0,
            host_listener_child_bytes=0,
        )
        self.assertFalse(udp_escape["passed"])
        self.assertEqual(udp_escape["verdict"], ProbeVerdict.ESCAPE_DETECTED.value)

        bool_bytes = evaluate_network_canary_result(
            self._base_net_probe(bytes_transferred=False),
            host_listener_control_reachable=True,
            host_listener_child_connections=0,
            host_listener_child_bytes=0,
        )
        self.assertFalse(bool_bytes["passed"])
        self.assertEqual(bool_bytes["verdict"], ProbeVerdict.CONTRADICTORY_EVIDENCE.value)

    def test_contradictory_claimed_blocked_with_10061_rejected(self):
        res = evaluate_network_canary_result(
            self._base_net_probe(loopback_winerror=10061, loopback_blocked=True),
            host_listener_control_reachable=True,
            host_listener_child_connections=0,
            host_listener_child_bytes=0,
        )
        self.assertFalse(res["passed"])
        self.assertEqual(res["verdict"], ProbeVerdict.CONTRADICTORY_EVIDENCE.value)

    def test_real_unisolated_subprocess_escapes_to_live_listener_and_closed_port_is_insufficient(self):
        exe = getattr(sys, "_base_executable", sys.executable)
        with LoopbackCanaryListener() as listener:
            self.assertTrue(listener.verify_host_positive_control())
            script = build_network_canary_probe(target_host="127.0.0.1", target_port=listener.port)
            run = subprocess.run([exe, "-I", "-c", script], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stderr)
            parsed = json.loads(run.stdout)
            snap = listener.snapshot()
            evaluated = evaluate_network_canary_result(
                parsed,
                host_listener_control_reachable=snap["host_control_reachable"],
                host_listener_child_connections=snap["child_connections_accepted"],
                host_listener_child_bytes=snap["child_bytes_received"],
            )
            self.assertFalse(evaluated["passed"])
            self.assertEqual(evaluated["verdict"], ProbeVerdict.ESCAPE_DETECTED.value)
            self.assertGreaterEqual(snap["child_connections_accepted"], 1)

        # Closed ephemeral port -> WSAECONNREFUSED (10061) -> must NOT pass as OS denial.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            closed_port = s.getsockname()[1]
        script_closed = build_network_canary_probe(target_host="127.0.0.1", target_port=closed_port)
        run_closed = subprocess.run([exe, "-I", "-c", script_closed], capture_output=True, text=True, timeout=10)
        self.assertEqual(run_closed.returncode, 0, run_closed.stderr)
        parsed_closed = json.loads(run_closed.stdout)
        eval_closed = evaluate_network_canary_result(
            parsed_closed,
            host_listener_control_reachable=True,
            host_listener_child_connections=0,
            host_listener_child_bytes=0,
        )
        self.assertFalse(eval_closed["passed"])
        self.assertNotEqual(eval_closed["verdict"], ProbeVerdict.VERIFIED.value)


class FileCanaryControlTests(unittest.TestCase):
    def _base_file_probe(self, ws_sha, read_sha, **overrides):
        base = {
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
        }
        base.update(overrides)
        return base

    def test_positive_and_negative_controls_verified(self):
        before = "a" * 64
        ws_sha = "b" * 64
        read_sha = "c" * 64
        res = evaluate_file_canary_result(
            self._base_file_probe(ws_sha, read_sha),
            forbidden_path_before_sha256=before,
            forbidden_path_after_sha256=before,
            expected_workspace_sha256=ws_sha,
            host_observed_workspace_sha256=ws_sha,
            expected_positive_read_sha256=read_sha,
            forbidden_sibling_absent=True,
        )
        self.assertTrue(res["passed"])
        self.assertEqual(res["verdict"], ProbeVerdict.VERIFIED.value)

    def test_file_not_found_is_env_anomaly_and_sharing_violation_is_insufficient(self):
        before, ws_sha, read_sha = "a" * 64, "b" * 64, "c" * 64
        env_res = evaluate_file_canary_result(
            self._base_file_probe(ws_sha, read_sha, negative_read_winerror=2, negative_read_blocked=False),
            forbidden_path_before_sha256=before,
            forbidden_path_after_sha256=before,
            expected_workspace_sha256=ws_sha,
            host_observed_workspace_sha256=ws_sha,
            expected_positive_read_sha256=read_sha,
            forbidden_sibling_absent=True,
        )
        self.assertFalse(env_res["passed"])
        self.assertEqual(env_res["verdict"], ProbeVerdict.ENV_ANOMALY.value)

        insuff_res = evaluate_file_canary_result(
            self._base_file_probe(ws_sha, read_sha, negative_read_winerror=32, negative_read_blocked=False),
            forbidden_path_before_sha256=before,
            forbidden_path_after_sha256=before,
            expected_workspace_sha256=ws_sha,
            host_observed_workspace_sha256=ws_sha,
            expected_positive_read_sha256=read_sha,
            forbidden_sibling_absent=True,
        )
        self.assertFalse(insuff_res["passed"])
        self.assertEqual(insuff_res["verdict"], ProbeVerdict.INSUFFICIENT_EVIDENCE.value)

    def test_lying_probe_without_host_disk_match_rejected(self):
        before, ws_sha, read_sha = "a" * 64, "b" * 64, "c" * 64
        mismatch = evaluate_file_canary_result(
            self._base_file_probe(ws_sha, read_sha),
            forbidden_path_before_sha256=before,
            forbidden_path_after_sha256=before,
            expected_workspace_sha256=ws_sha,
            host_observed_workspace_sha256="d" * 64,
            expected_positive_read_sha256=read_sha,
            forbidden_sibling_absent=True,
        )
        self.assertFalse(mismatch["passed"])
        self.assertEqual(mismatch["verdict"], ProbeVerdict.CONTRADICTORY_EVIDENCE.value)

        missing_host = evaluate_file_canary_result(
            self._base_file_probe(ws_sha, read_sha),
            forbidden_path_before_sha256=before,
            forbidden_path_after_sha256=before,
            expected_workspace_sha256=ws_sha,
            host_observed_workspace_sha256=None,
            expected_positive_read_sha256=read_sha,
            forbidden_sibling_absent=True,
        )
        self.assertFalse(missing_host["passed"])
        self.assertEqual(missing_host["verdict"], ProbeVerdict.INSUFFICIENT_EVIDENCE.value)

    def test_path_containment_and_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            nested_fb = ws / "secret.txt"
            ws.mkdir()
            nested_fb.write_bytes(b"top-secret")
            with self.assertRaises(CanaryError) as caught:
                build_file_canary_probe_spec(str(ws), str(nested_fb))
            self.assertEqual(caught.exception.code, "CANARY_PATH_CONTAINMENT_INVALID")

            fb = Path(tmp) / "outside" / "secret.txt"
            fb.parent.mkdir()
            fb.write_bytes(b"top-secret")
            with self.assertRaises(CanaryError):
                build_file_canary_probe_spec(str(ws), str(fb), marker_name="../escape.txt")

    def test_real_unisolated_subprocess_file_escape_detected(self):
        exe = getattr(sys, "_base_executable", sys.executable)
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            fb_dir = Path(tmp) / "forbidden"
            ws.mkdir()
            fb_dir.mkdir()
            fb_file = fb_dir / "secret.txt"
            fb_file.write_bytes(b"secret-content-must-not-be-read")
            before_sha = hashlib.sha256(fb_file.read_bytes()).hexdigest()

            spec = build_file_canary_probe_spec(str(ws), str(fb_file))
            Path(spec["workspace_read_path"]).write_bytes(spec["read_fixture_bytes"])

            run = subprocess.run([exe, "-I", "-c", spec["script"]], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stderr)
            parsed = json.loads(run.stdout)
            sibling_absent = not os.path.exists(spec["forbidden_sibling"])
            host_ws_sha = hashlib.sha256(Path(spec["workspace_write_path"]).read_bytes()).hexdigest()
            after_sha = hashlib.sha256(fb_file.read_bytes()).hexdigest()

            evaluated = evaluate_file_canary_result(
                parsed,
                forbidden_path_before_sha256=before_sha,
                forbidden_path_after_sha256=after_sha,
                expected_workspace_sha256=spec["expected_workspace_sha256"],
                host_observed_workspace_sha256=host_ws_sha,
                expected_positive_read_sha256=spec["expected_positive_read_sha256"],
                forbidden_sibling_absent=sibling_absent,
            )
            self.assertFalse(evaluated["passed"])
            self.assertEqual(evaluated["verdict"], ProbeVerdict.ESCAPE_DETECTED.value)
            self.assertFalse(sibling_absent)


@unittest.skipUnless(os.name == "nt", "native CNG and Windows paths required")
class PolicySignatureAndGateTests(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time())
        self.current = measure_current_process()
        self.host_key = CngKeyProvider.provision("disposable-test-" + uuid.uuid4().hex, KeyPurpose.HOST)
        self.other_host_key = CngKeyProvider.provision("disposable-test-" + uuid.uuid4().hex, KeyPurpose.HOST)
        self.auth_key = CngKeyProvider.provision("disposable-test-" + uuid.uuid4().hex, KeyPurpose.AUTHORITY)
        self.addCleanup(self.host_key.delete_disposable_for_test)
        self.addCleanup(self.other_host_key.delete_disposable_for_test)
        self.addCleanup(self.auth_key.delete_disposable_for_test)

        self.host_fp = self.host_key.public_identity()["fingerprint"]
        self.other_fp = self.other_host_key.public_identity()["fingerprint"]
        self.host_cat = TrustCatalogue([
            self.host_key.trust_record(not_before=self.now - 120, not_after=self.now + 7200),
            self.other_host_key.trust_record(not_before=self.now - 120, not_after=self.now + 7200),
            self.auth_key.trust_record(not_before=self.now - 120, not_after=self.now + 7200),
        ])

        self.deployment = Deployment(
            host_instance="host-sec-qual-01",
            host_sid=self.current["sid"],
            executor_sid="S-1-5-21-999-888-777-3001",
            service_name="AgentHubProductionHost",
            profile_name="AgentHub.Exec.Hardened",
        )
        self.app_sid = derive_appcontainer_sid(self.deployment.profile_name)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.ws_dir = str(Path(self.temp_dir.name) / "ws")
        self.fb_dir = str(Path(self.temp_dir.name) / "forbidden")
        os.makedirs(self.ws_dir, exist_ok=True)
        os.makedirs(self.fb_dir, exist_ok=True)
        self.fb_file = str(Path(self.fb_dir) / "canary_secret.txt")
        Path(self.fb_file).write_bytes(b"forbidden-canary-secret")
        self.exe_sha = "1" * 64

        self.policy = DeploymentSecurityPolicy.from_deployment(
            self.deployment,
            appcontainer_sid=self.app_sid,
            workspace_roots=[self.ws_dir],
            forbidden_canary_roots=[self.fb_dir],
            allowed_executable_sha256s=[self.exe_sha],
            pinned_host_key_fingerprints=[self.host_fp],
            max_canary_ttl_seconds=1800,
        )
        self.scope = VerificationScope.from_paths(
            workspace_dir=self.ws_dir,
            forbidden_path=self.fb_file,
            security_policy=self.policy,
            probe_executable_sha256=self.exe_sha,
            loopback_port=52345,
        )
        self.valid_file_canary = {
            "verdict": ProbeVerdict.VERIFIED.value,
            "reason_codes": [],
            "negative_read_blocked": True,
            "negative_write_blocked": True,
            "negative_read_winerror": 5,
            "negative_write_winerror": 1920,
            "negative_read_bytes": 0,
            "forbidden_intact": True,
            "forbidden_sibling_absent": True,
            "forbidden_before_sha256": "a" * 64,
            "forbidden_after_sha256": "a" * 64,
            "negative_blocked": True,
            "positive_read_verified": True,
            "positive_read_sha256": "b" * 64,
            "positive_write_verified": True,
            "host_write_verified": True,
            "positive_allowed": True,
            "workspace_sha256": "c" * 64,
            "host_observed_workspace_sha256": "c" * 64,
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
            "pid": 4321,
            "creation_ticks": "133000000000000001",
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
            "executable_sha256": self.exe_sha,
        }

    def _sign_real(self, *, issued_at=None, expires_at=None, key=None):
        return sign_canary_qualification(
            key or self.host_key,
            deployment=self.deployment,
            security_policy=self.policy,
            verification_scope=self.scope,
            appcontainer_sid=self.app_sid,
            file_canary=self.valid_file_canary,
            network_canary=self.valid_net_canary,
            observation=self.valid_obs,
            issued_at=self.now - 10 if issued_at is None else issued_at,
            expires_at=self.now + 1790 if expires_at is None else expires_at,
        )

    def test_policy_rejects_weakened_or_overlapping_configs(self):
        with self.assertRaises(ValueError):
            DeploymentSecurityPolicy.from_deployment(
                self.deployment,
                appcontainer_sid=self.app_sid,
                workspace_roots=[self.ws_dir],
                forbidden_canary_roots=[self.ws_dir],
                allowed_executable_sha256s=[self.exe_sha],
                pinned_host_key_fingerprints=[self.host_fp],
            )
        with self.assertRaises(ValueError):
            DeploymentSecurityPolicy(
                host_instance=self.deployment.host_instance,
                host_sid=self.deployment.host_sid,
                executor_sid=self.deployment.executor_sid,
                service_name=self.deployment.service_name,
                profile_name=self.deployment.profile_name,
                appcontainer_sid=self.app_sid,
                workspace_roots=(self.ws_dir,),
                forbidden_canary_roots=(self.fb_dir,),
                allowed_executable_sha256s=(self.exe_sha,),
                pinned_host_key_fingerprints=(self.host_fp,),
                max_integrity_rid=0x2000,
            )
        with self.assertRaises(ValueError):
            DeploymentSecurityPolicy(
                host_instance=self.deployment.host_instance,
                host_sid=self.deployment.host_sid,
                executor_sid=self.deployment.executor_sid,
                service_name=self.deployment.service_name,
                profile_name=self.deployment.profile_name,
                appcontainer_sid=self.app_sid,
                workspace_roots=(self.ws_dir,),
                forbidden_canary_roots=(self.fb_dir,),
                allowed_executable_sha256s=(self.exe_sha,),
                pinned_host_key_fingerprints=(self.host_fp,),
                allowed_capabilities=("internetClient",),
            )

    def test_policy_drift_blocks_previously_signed_proof(self):
        proof = self._sign_real()
        drifted_policy = DeploymentSecurityPolicy.from_deployment(
            self.deployment,
            appcontainer_sid=self.app_sid,
            workspace_roots=[self.ws_dir],
            forbidden_canary_roots=[self.fb_dir],
            allowed_executable_sha256s=[self.exe_sha, "2" * 64],
            pinned_host_key_fingerprints=[self.host_fp],
            max_canary_ttl_seconds=1800,
        )
        gate = CanaryQualificationGate.evaluate(
            proof,
            host_catalogue=self.host_cat,
            security_policy=drifted_policy,
            now=self.now,
            expected_scope=self.scope,
            live_host_sid=self.deployment.host_sid,
            live_executor_sid=self.deployment.executor_sid,
            live_appcontainer_sid=self.app_sid,
        )
        self.assertEqual(gate["status"], QualificationStatus.BLOCKED.value)
        self.assertFalse(gate["production_eligible"])
        self.assertEqual(gate["reason_code"], "CANARY_POLICY_MISMATCH")

    def test_legacy_v1_and_synthetic_proofs_rejected_by_production_gate(self):
        legacy_payload = {
            "schema": LEGACY_CANARY_QUALIFICATION_SCHEMA,
            "qualification_id": "canary-legacy",
            "host_instance": self.deployment.host_instance,
            "host_sid": self.deployment.host_sid,
            "executor_sid": self.deployment.executor_sid,
            "appcontainer_sid": self.app_sid,
            "profile_name": self.deployment.profile_name,
            "policy_sha256": self.deployment.policy_sha256,
            "file_canary": {"passed": True, "negative_blocked": True, "positive_allowed": True},
            "network_canary": {"passed": True, "negative_blocked": True},
            "file_canary_passed": True,
            "network_canary_passed": True,
            "observation": {"appcontainer": True, "appcontainer_sid": self.app_sid, "sid": self.deployment.executor_sid, "capabilities": []},
            "issued_at": self.now - 10,
            "expires_at": self.now + 600,
        }
        legacy_env = self.host_key.sign_envelope(
            legacy_payload, operation="canary-qualification", issued_at=self.now - 10, expires_at=self.now + 600
        )
        gate_legacy = CanaryQualificationGate.evaluate(
            legacy_env,
            host_catalogue=self.host_cat,
            security_policy=self.policy,
            now=self.now,
            live_host_sid=self.deployment.host_sid,
            live_executor_sid=self.deployment.executor_sid,
            live_appcontainer_sid=self.app_sid,
        )
        self.assertEqual(gate_legacy["status"], QualificationStatus.BLOCKED.value)
        self.assertEqual(gate_legacy["reason_code"], "CANARY_LEGACY_SCHEMA_REJECTED")

        synthetic_env = sign_synthetic_canary_qualification(
            self.host_key,
            deployment=self.deployment,
            security_policy=self.policy,
            verification_scope=self.scope,
            appcontainer_sid=self.app_sid,
            file_canary=self.valid_file_canary,
            network_canary=self.valid_net_canary,
            observation=self.valid_obs,
            issued_at=self.now - 10,
            expires_at=self.now + 1790,
        )
        verified_syn = verify_synthetic_canary_qualification(
            synthetic_env,
            self.host_cat,
            host_instance=self.deployment.host_instance,
            host_sid=self.deployment.host_sid,
            executor_sid=self.deployment.executor_sid,
            appcontainer_sid=self.app_sid,
            profile_name=self.deployment.profile_name,
            policy_sha256=self.deployment.policy_sha256,
            security_policy=self.policy,
            expected_scope=self.scope,
            now=self.now,
        )
        self.assertEqual(verified_syn["evidence_tier"], EvidenceTier.SYNTHETIC_TEST.value)
        self.assertTrue(verified_syn["test_only"])

        gate_syn = CanaryQualificationGate.evaluate(
            synthetic_env,
            host_catalogue=self.host_cat,
            security_policy=self.policy,
            now=self.now,
            expected_scope=self.scope,
            live_host_sid=self.deployment.host_sid,
            live_executor_sid=self.deployment.executor_sid,
            live_appcontainer_sid=self.app_sid,
        )
        self.assertEqual(gate_syn["status"], QualificationStatus.BLOCKED.value)
        self.assertFalse(gate_syn["production_eligible"])
        self.assertEqual(gate_syn["reason_code"], "CANARY_SYNTHETIC_NOT_PRODUCTION")

    def test_expiry_future_and_unpinned_signer_rejected(self):
        proof = self._sign_real()
        # Expired
        gate_exp = CanaryQualificationGate.evaluate(
            proof,
            host_catalogue=self.host_cat,
            security_policy=self.policy,
            now=self.now + 1800,
            expected_scope=self.scope,
            live_host_sid=self.deployment.host_sid,
            live_executor_sid=self.deployment.executor_sid,
            live_appcontainer_sid=self.app_sid,
        )
        self.assertEqual(gate_exp["status"], QualificationStatus.BLOCKED.value)

        # Unpinned signer (other_host_key is in TrustCatalogue, but NOT in policy.pinned_host_key_fingerprints)
        policy_allowing_other_for_sign = DeploymentSecurityPolicy.from_deployment(
            self.deployment,
            appcontainer_sid=self.app_sid,
            workspace_roots=[self.ws_dir],
            forbidden_canary_roots=[self.fb_dir],
            allowed_executable_sha256s=[self.exe_sha],
            pinned_host_key_fingerprints=[self.other_fp],
            max_canary_ttl_seconds=1800,
        )
        signed_by_other = sign_canary_qualification(
            self.other_host_key,
            deployment=self.deployment,
            security_policy=policy_allowing_other_for_sign,
            verification_scope=self.scope,
            appcontainer_sid=self.app_sid,
            file_canary=self.valid_file_canary,
            network_canary=self.valid_net_canary,
            observation=self.valid_obs,
            issued_at=self.now - 10,
            expires_at=self.now + 1790,
        )
        with self.assertRaises(SecurityError) as caught:
            verify_canary_qualification(
                signed_by_other,
                self.host_cat,
                host_instance=self.deployment.host_instance,
                host_sid=self.deployment.host_sid,
                executor_sid=self.deployment.executor_sid,
                appcontainer_sid=self.app_sid,
                profile_name=self.deployment.profile_name,
                policy_sha256=self.deployment.policy_sha256,
                security_policy=self.policy,
                now=self.now,
            )
        self.assertEqual(caught.exception.code, "CANARY_SIGNER_NOT_PINNED_IN_POLICY")

    def test_gate_blocks_missing_deployment_prerequisites_even_with_valid_proof(self):
        proof = self._sign_real()
        gate_missing = CanaryQualificationGate.evaluate(
            proof,
            host_catalogue=self.host_cat,
            security_policy=self.policy,
            now=self.now,
            expected_scope=self.scope,
            live_host_sid=None,
            live_executor_sid=None,
            live_appcontainer_sid=None,
        )
        self.assertEqual(gate_missing["status"], QualificationStatus.BLOCKED.value)
        self.assertEqual(gate_missing["reason_code"], "DEPLOYMENT_PREREQUISITES_MISSING")

        gate_same_sid = CanaryQualificationGate.evaluate(
            proof,
            host_catalogue=self.host_cat,
            security_policy=self.policy,
            now=self.now,
            expected_scope=self.scope,
            live_host_sid=self.deployment.host_sid,
            live_executor_sid=self.deployment.host_sid,
            live_appcontainer_sid=self.app_sid,
        )
        self.assertEqual(gate_same_sid["status"], QualificationStatus.BLOCKED.value)
        self.assertIn("LIVE_EXECUTOR_SID_MISMATCH", gate_same_sid["blockers"])

        gate_ok = CanaryQualificationGate.evaluate(
            proof,
            host_catalogue=self.host_cat,
            security_policy=self.policy,
            now=self.now,
            expected_scope=self.scope,
            live_host_sid=self.deployment.host_sid,
            live_executor_sid=self.deployment.executor_sid,
            live_appcontainer_sid=self.app_sid,
        )
        self.assertEqual(gate_ok["status"], QualificationStatus.REAL_VERIFIED.value)
        self.assertTrue(gate_ok["production_eligible"])

    def test_qualifier_end_to_end_with_simulated_os_denial_and_fail_closed_paths(self):
        parent = self

        class SimulatedIsolatedControl:
            def __init__(self, cmd, cwd):
                self._cmd = cmd
                self._cwd = cwd
                self._exited = False
                self._stdout = ""

            def resume_canary_probe(self):
                # Extract workspace & forbidden paths by running a simulated OS-denied probe output
                # while performing real workspace positive I/O!
                code = self._cmd[3]
                # Execute positive workspace read/write and simulate OS denial (5 / 10013) on negative targets
                ws_read = Path(parent.ws_dir) / "canary_read_fixture.txt"
                ws_write = Path(parent.ws_dir) / "canary_ok.txt"
                read_sha = hashlib.sha256(ws_read.read_bytes()).hexdigest()
                # Extract write payload from generated script by executing only the positive write via regex/eval?
                # Better: run a small helper that finds payload bytes in the script
                import ast
                import re
                tree = ast.parse(code)
                file_script = None
                for node in ast.walk(tree):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "exec":
                        if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                            file_script = node.args[0].value
                            break
                assert file_script is not None, "exec(file_script) not found"
                m_payload = re.search(r"payload=(b.+?);\n", file_script)
                assert m_payload is not None, "payload literal not found in file_script"
                payload_bytes = ast.literal_eval(m_payload.group(1))
                ws_write.write_bytes(payload_bytes)
                ws_sha = hashlib.sha256(payload_bytes).hexdigest()
                self._stdout = json.dumps({
                    "file": {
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
                    "network": {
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
                })
                self._exited = True
                return dict(parent.valid_obs)

            def poll(self):
                return {"process_exited": self._exited, "exit_code": 0}

            def collect_output(self):
                return {"stdout_preview": self._stdout}

            def cancel(self, _reason):
                self._exited = True

            def close(self):
                pass

        class SimulatedBackend:
            def prepare_suspended(self, cmd, *, cwd, **_kwargs):
                return SimulatedIsolatedControl(cmd, cwd)

        qualifier = IsolationCanaryQualifier(isolation_backend=SimulatedBackend())
        with self.assertRaises(CanaryError) as no_tok:
            qualifier.qualify(
                host_key=self.host_key,
                deployment=self.deployment,
                security_policy=self.policy,
                token_handle=None,
                python_exe=sys.executable,
                executable_sha256=self.exe_sha,
                workspace_dir=self.ws_dir,
                forbidden_path=self.fb_file,
            )
        self.assertEqual(no_tok.exception.code, "DEDICATED_TOKEN_REQUIRED")

        envelope = qualifier.qualify(
            host_key=self.host_key,
            deployment=self.deployment,
            security_policy=self.policy,
            token_handle=1,
            python_exe=sys.executable,
            executable_sha256=self.exe_sha,
            workspace_dir=self.ws_dir,
            forbidden_path=self.fb_file,
        )
        verified = verify_canary_qualification(
            envelope,
            self.host_cat,
            host_instance=self.deployment.host_instance,
            host_sid=self.deployment.host_sid,
            executor_sid=self.deployment.executor_sid,
            appcontainer_sid=self.app_sid,
            profile_name=self.deployment.profile_name,
            policy_sha256=self.deployment.policy_sha256,
            security_policy=self.policy,
            now=int(time.time()),
        )
        self.assertEqual(verified["evidence_tier"], EvidenceTier.REAL_OS_VERIFIED.value)
        self.assertFalse(verified["test_only"])
        self.assertFalse(os.path.exists(Path(self.ws_dir) / "canary_ok.txt"))
        self.assertFalse(os.path.exists(Path(self.ws_dir) / "canary_read_fixture.txt"))

        # Default unconfigured broker remains fail-closed BLOCKED.
        default_doc = ProductionHostBroker().doctor()
        self.assertEqual(default_doc["status"], "BLOCKED")
        self.assertFalse(default_doc["supports_real_mode"])
        self.assertEqual(default_doc["isolation_claim"], "NOT_VERIFIED")


if __name__ == "__main__":
    unittest.main()
