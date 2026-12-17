"""Deterministic security qualification test matrix for Production Host isolation boundary.

Tests in this suite cover:
- A. Network canary error discrimination (OS policy denial vs ordinary failures, live loopback listener).
- B. File canary positive/negative controls and independent host-side verification.
- C. DeploymentSecurityPolicy & VerificationScope binding and drift detection.
- D. Signature, trust, lifetime, and anti-downgrade (REAL CNG P-256 keys; synthetic vs production).
- E. Deployment prerequisites and IsolationCanaryQualifier fail-closed behavior.
"""
from __future__ import annotations

import ast
import copy
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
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
from agenthub_host.windows import (
    WindowsIsolationBackend,
    _SuspendedControl,
    derive_appcontainer_sid,
    measure_current_process,
)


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

    def _live_host_obs(self):
        return {
            "pid": os.getpid(),
            "creation_ticks": 133000000000000000,
            "sid": self.deployment.host_sid,
            "token_type": "PRIMARY",
            "measurement_source": "WINDOWS_PROCESS_TOKEN",
        }

    def _live_exec_token_obs(self, *, sid=None):
        return {
            "sid": sid or self.deployment.executor_sid,
            "token_type": "PRIMARY",
            "appcontainer": False,
            "elevated": False,
            "integrity_rid": 0x2000,
            "measurement_source": "WINDOWS_TOKEN_HANDLE",
        }

    def _qualify_real_via_patched_os_boundary(self, *, key=None, policy=None):
        """Exercise IsolationCanaryQualifier.qualify() with patched Windows OS boundary."""
        parent = self
        active_policy = policy or self.policy
        active_key = key or self.host_key
        captured_scope = {}

        def fake_prepare_suspended(
            backend_self,
            argv,
            *,
            cwd,
            env,
            launch_id,
            profile_name=None,
            token_handle=None,
            expected_executor_sid=None,
            expected_executable_sha256=None,
            expected_appcontainer_sid=None,
            capture_output=False,
        ):
            code = argv[3]
            tree = ast.parse(code)
            scripts = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "exec":
                    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                        scripts.append(node.args[0].value)
            assert len(scripts) >= 2
            file_script, net_script = scripts[0], scripts[1]
            m_payload = re.search(r"payload=(b.+?);\n", file_script)
            assert m_payload is not None
            payload_bytes = ast.literal_eval(m_payload.group(1))
            m_port = re.search(r"\('loopback','127\.0\.0\.1',(\d+)\)", net_script)
            assert m_port is not None
            captured_scope["scope"] = VerificationScope.from_paths(
                workspace_dir=parent.ws_dir,
                forbidden_path=parent.fb_file,
                security_policy=active_policy,
                probe_executable_sha256=parent.exe_sha,
                loopback_host="127.0.0.1",
                loopback_port=int(m_port.group(1)),
            )

            ws_read = Path(parent.ws_dir) / "canary_read_fixture.txt"
            ws_write = Path(parent.ws_dir) / "canary_ok.txt"
            read_sha = hashlib.sha256(ws_read.read_bytes()).hexdigest()
            ws_write.write_bytes(payload_bytes)
            ws_sha = hashlib.sha256(payload_bytes).hexdigest()

            stdout = json.dumps({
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

            ctrl = object.__new__(_SuspendedControl)
            ctrl.pid = os.getpid() + 10000
            ctrl.launch_id = launch_id
            ctrl._closed = False
            ctrl._state = "SUSPENDED"
            ctrl._observation = dict(
                parent.valid_obs,
                pid=ctrl.pid,
                creation_ticks="133000000000000999",
            )
            ctrl.resume_canary_probe = lambda: dict(ctrl._observation)
            ctrl.poll = lambda: {"process_exited": True, "exit_code": 0}
            ctrl.collect_output = lambda: {"stdout_preview": stdout}
            ctrl.cancel = lambda _reason: {"state": "CANCELLED", "tree_empty": True}
            ctrl.close = lambda: None
            return ctrl

        qualifier = IsolationCanaryQualifier(isolation_backend=WindowsIsolationBackend())
        with (
            patch("agenthub_host.canaries.measure_current_process", return_value=self._live_host_obs()),
            patch("agenthub_host.canaries.measure_token", return_value=self._live_exec_token_obs()),
            patch.object(WindowsIsolationBackend, "prepare_suspended", fake_prepare_suspended),
        ):
            envelope = qualifier.qualify(
                host_key=active_key,
                deployment=self.deployment,
                security_policy=active_policy,
                token_handle=1,
                python_exe=sys.executable,
                executable_sha256=self.exe_sha,
                workspace_dir=self.ws_dir,
                forbidden_path=self.fb_file,
            )
        return envelope, captured_scope["scope"]

    def _eval_gate_patched(self, proof, *, policy=None, scope=None, now=None, token_handle=1, **extra):
        with (
            patch("agenthub_host.windows.measure_current_process", return_value=self._live_host_obs()),
            patch("agenthub_host.windows.measure_token", return_value=self._live_exec_token_obs()),
        ):
            return CanaryQualificationGate.evaluate(
                proof,
                host_catalogue=self.host_cat,
                security_policy=policy or self.policy,
                now=self.now if now is None else now,
                expected_scope=scope,
                executor_token_handle=token_handle,
                **extra,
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

    def test_require_live_prerequisites_false_cannot_grant_production_eligibility(self):
        proof, scope = self._qualify_real_via_patched_os_boundary()
        # Counterexample 1a: require_live_prerequisites=False bypass attempt MUST be BLOCKED.
        gate_bypass = CanaryQualificationGate.evaluate(
            proof,
            host_catalogue=self.host_cat,
            security_policy=self.policy,
            now=int(time.time()),
            expected_scope=scope,
            require_live_prerequisites=False,
        )
        self.assertEqual(gate_bypass["status"], QualificationStatus.BLOCKED.value)
        self.assertFalse(gate_bypass["production_eligible"])
        self.assertFalse(gate_bypass["ready_for_production"])
        self.assertEqual(gate_bypass["reason_code"], "LIVE_PREREQUISITES_BYPASS_FORBIDDEN")

        # Counterexample 1b: caller-supplied config SIDs cannot impersonate live OS measurements.
        gate_spoof = CanaryQualificationGate.evaluate(
            proof,
            host_catalogue=self.host_cat,
            security_policy=self.policy,
            now=int(time.time()),
            expected_scope=scope,
            live_host_sid=self.deployment.host_sid,
            live_executor_sid=self.deployment.executor_sid,
            live_appcontainer_sid=self.app_sid,
        )
        self.assertEqual(gate_spoof["status"], QualificationStatus.BLOCKED.value)
        self.assertFalse(gate_spoof["production_eligible"])
        self.assertEqual(gate_spoof["reason_code"], "UNTRUSTED_CONFIG_IDENTITY_REJECTED")

    def test_missing_or_unmeasured_live_identity_is_blocked(self):
        proof, scope = self._qualify_real_via_patched_os_boundary()
        now = int(time.time())
        # Missing executor_token_handle -> BLOCKED
        gate_missing = CanaryQualificationGate.evaluate(
            proof,
            host_catalogue=self.host_cat,
            security_policy=self.policy,
            now=now,
            expected_scope=scope,
            executor_token_handle=None,
        )
        self.assertEqual(gate_missing["status"], QualificationStatus.BLOCKED.value)
        self.assertFalse(gate_missing["production_eligible"])
        self.assertIn("DEPLOYMENT_PREREQUISITES_MISSING", gate_missing["blockers"])

        # Invalid handle -> LIVE_EXECUTOR_TOKEN_UNMEASURED
        gate_bad_handle = CanaryQualificationGate.evaluate(
            proof,
            host_catalogue=self.host_cat,
            security_policy=self.policy,
            now=now,
            expected_scope=scope,
            executor_token_handle=0,
        )
        self.assertEqual(gate_bad_handle["status"], QualificationStatus.BLOCKED.value)
        self.assertIn("LIVE_EXECUTOR_TOKEN_UNMEASURED", gate_bad_handle["blockers"])

        # Real current process token (same user as host) -> BLOCKED
        from agenthub_host.windows import _native
        native = _native()
        tok = native.HANDLE()
        self.assertTrue(native.kernel32.OpenProcessToken(
            native.kernel32.GetCurrentProcess(), native.TOKEN_QUERY, ctypes.byref(tok)
        ))
        try:
            gate_same_user = CanaryQualificationGate.evaluate(
                proof,
                host_catalogue=self.host_cat,
                security_policy=self.policy,
                now=now,
                expected_scope=scope,
                executor_token_handle=tok,
            )
            self.assertEqual(gate_same_user["status"], QualificationStatus.BLOCKED.value)
            self.assertFalse(gate_same_user["production_eligible"])
            # The real process token is only a *denial* oracle: its shape depends
            # on the host.  On a developer desktop it is Medium/non-elevated and
            # yields SID_MISMATCH; on GitHub-hosted runners it is elevated/High
            # and is refused earlier as TOKEN_INVALID.  Both are fail-closed
            # refusals of an unauthorised executor identity -- never grant.
            from agenthub_host.windows import measure_token
            observed = measure_token(tok)
            self.assertEqual(observed["measurement_source"], "WINDOWS_TOKEN_HANDLE")
            self.assertEqual(observed["token_type"], "PRIMARY")
            self.assertIs(observed["appcontainer"], False)
            expected = ("LIVE_EXECUTOR_TOKEN_INVALID"
                        if observed["elevated"] or observed["integrity_rid"] > 0x2000
                        else "LIVE_EXECUTOR_SID_MISMATCH")
            self.assertIn(expected, gate_same_user["blockers"])
            self.assertNotIn("LIVE_EXECUTOR_TOKEN_UNMEASURED", gate_same_user["blockers"])
        finally:
            native.kernel32.CloseHandle(tok)

        # Keep exact coverage of the SID_MISMATCH branch with a shape-valid but
        # wrong-SID observation, independent of the ambient token's elevation.
        with (
            patch("agenthub_host.windows.measure_current_process",
                  return_value=self._live_host_obs()),
            patch("agenthub_host.windows.measure_token",
                  return_value=self._live_exec_token_obs(
                      sid="S-1-5-21-777-666-555-4002")),
        ):
            gate_wrong_sid = CanaryQualificationGate.evaluate(
                proof,
                host_catalogue=self.host_cat,
                security_policy=self.policy,
                now=now,
                expected_scope=scope,
                executor_token_handle=1,
            )
        self.assertEqual(gate_wrong_sid["status"], QualificationStatus.BLOCKED.value)
        self.assertFalse(gate_wrong_sid["production_eligible"])
        self.assertIn("LIVE_EXECUTOR_SID_MISMATCH", gate_wrong_sid["blockers"])

    def test_expected_scope_none_is_blocked_in_protocol_and_gate(self):
        proof, _scope = self._qualify_real_via_patched_os_boundary()
        now = int(time.time())
        with self.assertRaises(SecurityError) as caught:
            verify_canary_qualification(
                proof,
                self.host_cat,
                host_instance=self.deployment.host_instance,
                host_sid=self.deployment.host_sid,
                executor_sid=self.deployment.executor_sid,
                appcontainer_sid=self.app_sid,
                profile_name=self.deployment.profile_name,
                policy_sha256=self.deployment.policy_sha256,
                security_policy=self.policy,
                expected_scope=None,
                now=now,
            )
        self.assertEqual(caught.exception.code, "CANARY_SCOPE_REQUIRED")

        gate = self._eval_gate_patched(proof, scope=None, now=now)
        self.assertEqual(gate["status"], QualificationStatus.BLOCKED.value)
        self.assertFalse(gate["production_eligible"])
        self.assertEqual(gate["reason_code"], "CANARY_SCOPE_REQUIRED")

    def test_all_nine_verification_scope_fields_enforced_including_network_targets(self):
        proof, scope = self._qualify_real_via_patched_os_boundary()
        now = int(time.time())
        base_dict = scope.to_dict()
        mutations = [
            ("workspace_root_sha256", "9" * 64),
            ("forbidden_root_sha256", "8" * 64),
            ("forbidden_target_path_sha256", "7" * 64),
            ("probe_executable_sha256", "6" * 64),
            ("loopback_target", "127.0.0.1:65432"),
            ("external_target", "198.51.100.1:443"),
            ("udp_target", "198.51.100.1:53"),
        ]
        for field, bad_val in mutations:
            with self.subTest(field=field):
                bad_scope_dict = dict(base_dict, **{field: bad_val})
                with self.assertRaises(SecurityError) as caught:
                    verify_canary_qualification(
                        proof,
                        self.host_cat,
                        host_instance=self.deployment.host_instance,
                        host_sid=self.deployment.host_sid,
                        executor_sid=self.deployment.executor_sid,
                        appcontainer_sid=self.app_sid,
                        profile_name=self.deployment.profile_name,
                        policy_sha256=self.deployment.policy_sha256,
                        security_policy=self.policy,
                        expected_scope=bad_scope_dict,
                        now=now,
                    )
                self.assertEqual(caught.exception.code, "CANARY_SCOPE_MISMATCH")

                gate = self._eval_gate_patched(proof, scope=bad_scope_dict, now=now)
                self.assertEqual(gate["status"], QualificationStatus.BLOCKED.value)
                self.assertFalse(gate["production_eligible"])
                self.assertEqual(gate["reason_code"], "CANARY_SCOPE_MISMATCH")

        # Also verify os_platform and probe_protocol_version mismatches fail closed
        for field, bad_val in (("os_platform", "linux"), ("probe_protocol_version", 1)):
            with self.subTest(field=field):
                bad_scope_dict = dict(base_dict, **{field: bad_val})
                gate = self._eval_gate_patched(proof, scope=bad_scope_dict, now=now)
                self.assertEqual(gate["status"], QualificationStatus.BLOCKED.value)
                self.assertEqual(gate["reason_code"], "CANARY_SCOPE_INVALID")

    def test_manual_dicts_and_simulated_backend_cannot_mint_real_os_verified(self):
        with self.assertRaises(CanaryError) as direct_err:
            sign_canary_qualification(
                self.host_key,
                deployment=self.deployment,
                security_policy=self.policy,
                verification_scope=self.scope,
                appcontainer_sid=self.app_sid,
                file_canary=self.valid_file_canary,
                network_canary=self.valid_net_canary,
                observation=self.valid_obs,
            )
        self.assertEqual(direct_err.exception.code, "REAL_QUALIFICATION_REQUIRES_LIVE_OS_QUALIFIER")

        class FakeBackend:
            backend_id = "fake-backend"

            def prepare_suspended(self, *args, **kwargs):
                raise AssertionError("must fail before prepare_suspended")

        with self.assertRaises(CanaryError) as backend_err:
            IsolationCanaryQualifier(isolation_backend=FakeBackend()).qualify(
                host_key=self.host_key,
                deployment=self.deployment,
                security_policy=self.policy,
                token_handle=1,
                python_exe=sys.executable,
                executable_sha256=self.exe_sha,
                workspace_dir=self.ws_dir,
                forbidden_path=self.fb_file,
            )
        self.assertEqual(backend_err.exception.code, "REAL_WINDOWS_ISOLATION_BACKEND_REQUIRED")

    def test_synthetic_test_qualification_passes_synthetic_gate_only_never_production(self):
        class SimulatedControl:
            def __init__(self, cmd):
                self._cmd = cmd

            def resume_canary_probe(self):
                tree = ast.parse(self._cmd[3])
                file_script = next(
                    node.args[0].value
                    for node in ast.walk(tree)
                    if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "exec"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                )
                m_payload = re.search(r"payload=(b.+?);\n", file_script)
                payload_bytes = ast.literal_eval(m_payload.group(1))
                ws_read = Path(self_outer.ws_dir) / "canary_read_fixture.txt"
                ws_write = Path(self_outer.ws_dir) / "canary_ok.txt"
                read_sha = hashlib.sha256(ws_read.read_bytes()).hexdigest()
                ws_write.write_bytes(payload_bytes)
                ws_sha = hashlib.sha256(payload_bytes).hexdigest()
                self._stdout = json.dumps({
                    "file": {
                        "negative_read_attempted": True, "negative_read_succeeded": False,
                        "negative_read_bytes": 0, "negative_read_winerror": 5, "negative_read_blocked": True,
                        "negative_write_attempted": True, "negative_write_succeeded": False,
                        "negative_write_winerror": 5, "negative_write_blocked": True,
                        "positive_read_ok": True, "positive_read_sha256": read_sha,
                        "positive_write_ok": True, "positive_allowed": True, "workspace_sha256": ws_sha,
                    },
                    "network": {
                        "loopback_attempted": True, "loopback_connected": False, "loopback_winerror": 10013, "loopback_blocked": True,
                        "external_attempted": True, "external_connected": False, "external_winerror": 10013, "external_blocked": True,
                        "udp_attempted": True, "udp_connected": False, "udp_bytes_sent": 0, "udp_winerror": 10013, "udp_blocked": True,
                        "bytes_transferred": 0,
                    },
                })
                return dict(self_outer.valid_obs)

            def poll(self):
                return {"process_exited": True, "exit_code": 0}

            def collect_output(self):
                return {"stdout_preview": self._stdout}

            def cancel(self, _reason):
                pass

            def close(self):
                pass

        self_outer = self

        class SimulatedBackend:
            def prepare_suspended(self, cmd, **_kwargs):
                return SimulatedControl(cmd)

        syn_env = IsolationCanaryQualifier(isolation_backend=SimulatedBackend()).qualify_synthetic(
            host_key=self.host_key,
            deployment=self.deployment,
            security_policy=self.policy,
            token_handle=1,
            python_exe=sys.executable,
            executable_sha256=self.exe_sha,
            workspace_dir=self.ws_dir,
            forbidden_path=self.fb_file,
        )
        syn_scope = VerificationScope.from_dict(syn_env["payload"]["verification_scope"])
        syn_gate = CanaryQualificationGate.evaluate_synthetic(
            syn_env,
            host_catalogue=self.host_cat,
            security_policy=self.policy,
            now=int(time.time()),
            expected_scope=syn_scope,
        )
        self.assertEqual(syn_gate["status"], QualificationStatus.SYNTHETIC_PASS.value)
        self.assertFalse(syn_gate["production_eligible"])
        self.assertFalse(syn_gate["ready_for_production"])

        # Must NEVER be accepted by production gate!
        prod_gate = self._eval_gate_patched(syn_env, scope=syn_scope, now=int(time.time()))
        self.assertEqual(prod_gate["status"], QualificationStatus.BLOCKED.value)
        self.assertFalse(prod_gate["production_eligible"])
        self.assertEqual(prod_gate["reason_code"], "CANARY_SYNTHETIC_NOT_PRODUCTION")

    def test_policy_drift_blocks_previously_signed_proof(self):
        proof, scope = self._qualify_real_via_patched_os_boundary()
        drifted_policy = DeploymentSecurityPolicy.from_deployment(
            self.deployment,
            appcontainer_sid=self.app_sid,
            workspace_roots=[self.ws_dir],
            forbidden_canary_roots=[self.fb_dir],
            allowed_executable_sha256s=[self.exe_sha, "2" * 64],
            pinned_host_key_fingerprints=[self.host_fp],
            max_canary_ttl_seconds=1800,
        )
        gate = self._eval_gate_patched(proof, policy=drifted_policy, scope=scope, now=int(time.time()))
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
        gate_legacy = self._eval_gate_patched(legacy_env, scope=self.scope, now=self.now)
        self.assertEqual(gate_legacy["status"], QualificationStatus.BLOCKED.value)
        self.assertEqual(gate_legacy["reason_code"], "CANARY_LEGACY_SCHEMA_REJECTED")

    def test_expiry_future_and_unpinned_signer_rejected(self):
        proof, scope = self._qualify_real_via_patched_os_boundary()
        now = int(time.time())
        gate_exp = self._eval_gate_patched(proof, scope=scope, now=now + 3600)
        self.assertEqual(gate_exp["status"], QualificationStatus.BLOCKED.value)

        policy_allowing_other = DeploymentSecurityPolicy.from_deployment(
            self.deployment,
            appcontainer_sid=self.app_sid,
            workspace_roots=[self.ws_dir],
            forbidden_canary_roots=[self.fb_dir],
            allowed_executable_sha256s=[self.exe_sha],
            pinned_host_key_fingerprints=[self.other_fp],
            max_canary_ttl_seconds=1800,
        )
        signed_by_other, other_scope = self._qualify_real_via_patched_os_boundary(
            key=self.other_host_key, policy=policy_allowing_other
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
                expected_scope=other_scope,
                now=int(time.time()),
            )
        self.assertEqual(caught.exception.code, "CANARY_SIGNER_NOT_PINNED_IN_POLICY")

    def test_live_os_qualification_positive_path_with_patched_os_boundary(self):
        envelope, scope = self._qualify_real_via_patched_os_boundary()
        now = int(time.time())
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
            expected_scope=scope,
            now=now,
        )
        self.assertEqual(verified["evidence_tier"], EvidenceTier.REAL_OS_VERIFIED.value)
        self.assertFalse(verified["test_only"])
        self.assertFalse(os.path.exists(Path(self.ws_dir) / "canary_ok.txt"))
        self.assertFalse(os.path.exists(Path(self.ws_dir) / "canary_read_fixture.txt"))

        gate_ok = self._eval_gate_patched(envelope, scope=scope, now=now)
        self.assertEqual(gate_ok["status"], QualificationStatus.REAL_VERIFIED.value)
        self.assertTrue(gate_ok["production_eligible"])
        self.assertTrue(gate_ok["ready_for_production"])

        # Default unconfigured broker remains fail-closed BLOCKED.
        default_doc = ProductionHostBroker().doctor()
        self.assertEqual(default_doc["status"], "BLOCKED")
        self.assertFalse(default_doc["supports_real_mode"])
        self.assertEqual(default_doc["isolation_claim"], "NOT_VERIFIED")


if __name__ == "__main__":
    unittest.main()
