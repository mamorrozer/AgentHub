"""SCM callbacks are SYNTHETIC; console dispatcher refusal is REAL read-only."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch


class MissingService(unittest.TestCase):
    def test_native_service_entrypoint_exists(self):
        self.assertIsNotNone(importlib.util.find_spec("agenthub_host.service"),
                             "native Windows SCM service entrypoint missing")


if importlib.util.find_spec("agenthub_host.service") is not None:
    from agenthub_host.service import (ServiceController, ServiceStartupError, RuntimeDependencies,
                                       ConfiguredRuntime, _ReadOnlyJournal,
                                       load_pinned_json, START_PENDING, RUNNING,
                                       STOP_PENDING, STOPPED)

    class FakeRuntime:
        def __init__(self, report=None, error=None):
            self.report = report or {"status": "READY", "supports_real_mode": True,
                                     "test_only": False}
            self.error, self.closed = error, False
            self.started = threading.Event()

        def startup(self):
            self.started.set()
            if self.error:
                raise self.error
            return self.report

        def close(self):
            self.closed = True

    class ScmLifecycleTests(unittest.TestCase):
        def test_blocked_doctor_never_reports_running_and_closes_resources(self):
            runtime = FakeRuntime({"status": "BLOCKED", "blockers": ["NO_ISOLATION"]})
            statuses = []
            controller = ServiceController(lambda: runtime, statuses.append)
            controller.run()
            self.assertEqual([s["state"] for s in statuses], [START_PENDING, STOPPED])
            self.assertEqual(statuses[-1]["win32_exit_code"], 1066)
            self.assertNotEqual(statuses[-1]["service_specific_exit_code"], 0)
            self.assertEqual(controller.last_report["status"], "BLOCKED")
            self.assertTrue(runtime.closed)

        def test_stop_and_shutdown_signal_then_cleanup_and_stopped(self):
            for control in (1, 5):
                with self.subTest(control=control):
                    runtime, statuses = FakeRuntime(), []
                    controller = ServiceController(lambda: runtime, statuses.append)
                    worker = threading.Thread(target=controller.run)
                    worker.start()
                    self.assertTrue(controller.running_event.wait(3))
                    self.assertEqual(controller.control(control), 0)
                    worker.join(3)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual([s["state"] for s in statuses],
                                     [START_PENDING, RUNNING, STOP_PENDING, STOPPED])
                    self.assertEqual(statuses[-1]["win32_exit_code"], 0)
                    self.assertTrue(runtime.closed)

        def test_startup_exception_is_visible_failure_and_no_running(self):
            runtime, statuses = FakeRuntime(error=RuntimeError("synthetic startup failure")), []
            controller = ServiceController(lambda: runtime, statuses.append)
            controller.run()
            self.assertTrue(runtime.closed)
            self.assertEqual(statuses[-1]["state"], STOPPED)
            self.assertEqual(statuses[-1]["win32_exit_code"], 1066)
            self.assertNotIn(RUNNING, [s["state"] for s in statuses])

        def test_synthetic_ready_marker_is_not_production_ready(self):
            runtime, statuses = FakeRuntime({"status": "READY", "supports_real_mode": True,
                                             "test_only": True}), []
            ServiceController(lambda: runtime, statuses.append).run()
            self.assertNotIn(RUNNING, [s["state"] for s in statuses])

        def test_unknown_control_does_not_stop_or_launch(self):
            statuses = []
            controller = ServiceController(FakeRuntime, statuses.append)
            self.assertEqual(controller.control(128), 120)
            self.assertFalse(controller.stop_event.is_set())

        def test_cleanup_failure_is_reported_as_service_failure(self):
            class BadClose(FakeRuntime):
                def close(self):
                    raise RuntimeError("cleanup failed")
            statuses = []
            controller = ServiceController(lambda: BadClose({"status": "BLOCKED"}), statuses.append)
            controller.run()
            self.assertEqual(statuses[-1]["win32_exit_code"], 1066)
            self.assertIn("CLEANUP_FAILED", controller.last_report["blockers"])

        def test_post_dispatch_doctor_can_block_before_service_running(self):
            class Runtime(FakeRuntime):
                def start_dispatch(self):
                    self.dispatch_started = True
                def doctor(self):
                    return {"status": "BLOCKED", "supports_real_mode": False,
                            "test_only": False, "blockers": ["PIPE_DIED_DURING_STARTUP"]}
            runtime, statuses = Runtime(), []
            controller = ServiceController(lambda: runtime, statuses.append)
            controller.run()
            self.assertNotIn(RUNNING, [status["state"] for status in statuses])
            self.assertIn("PRODUCTION_STARTUP_BLOCKED_AFTER_DISPATCH",
                          controller.last_report["blockers"])
            self.assertTrue(runtime.closed)

    class PinnedConfigurationTests(unittest.TestCase):
        def test_security_policy_and_scope_must_be_pinned_and_bound(self):
            import hashlib
            from agenthub_host.broker import Deployment
            from agenthub_host.security_policy import DeploymentSecurityPolicy, VerificationScope
            deployment = Deployment("host", "S-1-5-21-1", "S-1-5-21-2", "svc", "profile")
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                workspace = root / "workspace"
                forbidden = root / "forbidden"
                workspace.mkdir()
                forbidden.mkdir()
                policy = DeploymentSecurityPolicy.from_deployment(
                    deployment, appcontainer_sid="S-1-15-2-123456",
                    workspace_roots=[str(workspace)],
                    forbidden_canary_roots=[str(forbidden)],
                    allowed_executable_sha256s=["a" * 64],
                    pinned_host_key_fingerprints=["b" * 64],
                )
                scope = VerificationScope.from_paths(
                    workspace_dir=str(workspace),
                    forbidden_path=str(forbidden / "secret.txt"),
                    security_policy=policy, probe_executable_sha256="a" * 64,
                )
                policy_path, scope_path = root / "security-policy.json", root / "scope.json"
                policy_bytes = json.dumps(policy.to_dict(), sort_keys=True).encode("utf-8")
                scope_bytes = json.dumps(scope.to_dict(), sort_keys=True).encode("utf-8")
                policy_path.write_bytes(policy_bytes)
                scope_path.write_bytes(scope_bytes)
                runtime = ConfiguredRuntime(SimpleNamespace(
                    security_policy=str(policy_path),
                    security_policy_sha256=hashlib.sha256(policy_bytes).hexdigest(),
                    verification_scope=str(scope_path),
                    verification_scope_sha256=hashlib.sha256(scope_bytes).hexdigest(),
                ))
                loaded_policy, loaded_scope = runtime._pinned_security_inputs(deployment)
                self.assertEqual(loaded_policy.security_policy_sha256,
                                 policy.security_policy_sha256)
                self.assertEqual(loaded_scope.to_dict(), scope.to_dict())
                policy_path.write_bytes(policy_bytes + b" ")
                with self.assertRaisesRegex(ServiceStartupError, "DIGEST_MISMATCH"):
                    runtime._pinned_security_inputs(deployment)

        def test_missing_security_policy_pins_fail_before_key_open(self):
            from agenthub_host.broker import Deployment
            args = SimpleNamespace()
            runtime = ConfiguredRuntime(args)
            deployment = Deployment("host", "S-1-5-21-1", "S-1-5-21-2", "svc", "profile")
            with self.assertRaisesRegex(ServiceStartupError,
                                        "PINNED_SECURITY_POLICY_AND_SCOPE_REQUIRED"):
                runtime._pinned_security_inputs(deployment)

        def test_doctor_dispatch_readiness_tracks_live_listener(self):
            runtime = ConfiguredRuntime(SimpleNamespace())
            runtime.broker = MagicMock()
            runtime.broker.doctor.side_effect = lambda: {
                "status": "READY" if runtime.broker.dispatch_ready else "BLOCKED",
                "supports_real_mode": runtime.broker.dispatch_ready,
            }
            runtime.dispatch_server = SimpleNamespace(ready=False)
            self.assertEqual(runtime.doctor()["status"], "BLOCKED")
            runtime.dispatch_server.ready = True
            self.assertEqual(runtime.doctor()["status"], "READY")

        def test_digest_pin_and_duplicate_keys_rejected(self):
            import hashlib
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "public.json"
                data = b'{"service_name":"Example"}'
                path.write_bytes(data)
                expected = hashlib.sha256(data).hexdigest()
                self.assertEqual(load_pinned_json(path, expected)["service_name"], "Example")
                with self.assertRaises(ServiceStartupError):
                    load_pinned_json(path, "0" * 64)
                duplicate = b'{"name":1,"name":2}'
                path.write_bytes(duplicate)
                with self.assertRaises(ServiceStartupError):
                    load_pinned_json(path, hashlib.sha256(duplicate).hexdigest())

        def test_startup_opens_existing_host_key_and_recovers_without_claiming_ready(self):
            from agenthub_host.keys import KeyPurpose
            deployment = {"host_instance": "host", "host_sid": "S-1-5-21-1",
                          "executor_sid": "S-1-5-21-2", "service_name": "AgentHubHost",
                          "profile_name": "disposable"}
            args = SimpleNamespace(service_name="AgentHubHost", deployment="public.json",
                                   deployment_sha256="0"*64, authority_trust="trust.json",
                                   authority_trust_sha256="0"*64, host_key_name="host",
                                   host_key_fingerprint="a"*64, journal=None)
            key, journal, broker = MagicMock(), MagicMock(), MagicMock()
            key.public_identity.return_value = {"fingerprint": "a"*64}
            journal.audit.return_value = {"valid": True}
            journal.recover.return_value = ["historical-launch"]
            broker.service_instance = "new-instance"
            broker.doctor.return_value = {"status": "READY", "supports_real_mode": True,
                                           "blockers": []}
            policy, scope = object(), object()
            grant_provider = lambda: None
            executor_token_provider = lambda: None
            executable_pin_provider = lambda _: "0" * 64
            dependencies = RuntimeDependencies(
                external_replay_anchor=None,
                grant_provider=grant_provider,
                executor_token_provider=executor_token_provider,
                executable_pin_provider=executable_pin_provider,
            )
            with tempfile.TemporaryDirectory() as directory:
                args.journal = str(Path(directory) / "existing.sqlite")
                Path(args.journal).touch()
                with patch("agenthub_host.service.load_pinned_json", side_effect=[deployment,
                            [{"purpose": "authority"}]]), \
                     patch("agenthub_host.service.measure_current_process", return_value={
                         "sid": deployment["host_sid"], "token_type": "PRIMARY"}), \
                     patch("agenthub_host.service.TrustCatalogue"), \
                     patch("agenthub_host.service.CngKeyProvider.open", return_value=key) as opened, \
                     patch("agenthub_host.service.CngKeyProvider.provision") as provisioned, \
                     patch("agenthub_host.service.ReplayJournal", return_value=journal), \
                     patch.object(ConfiguredRuntime, "_pinned_security_inputs",
                                  return_value=(policy, scope)), \
                     patch("agenthub_host.service.ProductionHostBroker", return_value=broker) as broker_factory:
                    runtime = ConfiguredRuntime(args, dependencies=dependencies)
                    try:
                        report = runtime.startup()
                    finally:
                        runtime.close()
                    self.assertEqual(report["status"], "BLOCKED")
                    self.assertFalse(report["supports_real_mode"])
                    self.assertFalse(report["journal_recovery"]["automatic_retry_permitted"])
                    self.assertIn("AUTHENTICATED_DISPATCH_NOT_READY", report["blockers"])
                    opened.assert_called_once_with("host", KeyPurpose.HOST)
                    provisioned.assert_not_called()
                    journal.recover.assert_called_once_with("new-instance")
                    self.assertIs(broker_factory.call_args.kwargs["grant_provider"],
                                  grant_provider)
                    self.assertIs(broker_factory.call_args.kwargs["executor_token_provider"],
                                  executor_token_provider)
                    self.assertIs(broker_factory.call_args.kwargs["executable_pin_provider"],
                                  executable_pin_provider)
                    self.assertIs(broker_factory.call_args.kwargs["security_policy"], policy)
                    self.assertIs(broker_factory.call_args.kwargs["expected_scope"], scope)
                    key.close.assert_called_once()

        def test_read_only_journal_refuses_live_wal_instead_of_stale_health(self):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "journal.sqlite"
                path.touch()
                Path(str(path) + "-wal").write_bytes(b"uncheckpointed")
                with self.assertRaisesRegex(ServiceStartupError, "QUIESCENT"):
                    _ReadOnlyJournal(path)

    @unittest.skipUnless(os.name == "nt", "REAL native dispatcher refusal requires Windows")
    class NativeConsoleRefusalTests(unittest.TestCase):
        def test_console_is_not_a_service_and_never_opens_config_or_keys(self):
            result = subprocess.run([sys.executable, "-B", "-m", "agenthub_host.service", "run",
                "--service-name", "AgentHubDisposableUninstalledTest",
                "--deployment", "DOES-NOT-EXIST-public.json", "--deployment-sha256", "0" * 64,
                "--authority-trust", "DOES-NOT-EXIST-trust.json", "--authority-trust-sha256", "0" * 64,
                "--host-key-name", "DOES-NOT-EXIST", "--host-key-fingerprint", "0" * 64,
                "--journal", "DOES-NOT-EXIST.sqlite"], capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 2, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["reason_code"], "SCM_DISPATCHER_REQUIRED")
            self.assertEqual(report["winerror"], 1063)
