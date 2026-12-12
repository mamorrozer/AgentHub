from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agenthub_workers.broker_port import HostLaunchBrokerPort
from agenthub_workers.base import BaseWorkerAdapter
from agenthub_workers.security_tier import ExecutionTier
import l01.bridge as l01_bridge


class _HostBroker:
    is_host_broker = True
    test_only = False
    supports_real_mode = True

    def doctor(self):
        return {"status": "READY"}


class L01SecurityPinWiringTests(unittest.TestCase):
    def setUp(self):
        self.broker = _HostBroker()
        self.catalogue = object()
        self.deployment = object()
        self.policy = object()
        self.scope = object()

    def test_resolve_broker_passes_all_caller_pins_to_ready_verifier(self):
        expected = {"ready": True, "code": "OK"}
        with patch.object(
            l01_bridge.host_broker, "verify_production_broker_ready",
            return_value=expected,
        ) as verify:
            broker, report = l01_bridge._resolve_broker(
                Path(tempfile.gettempdir()),
                tier=ExecutionTier.REAL_LOW_PRIVILEGE,
                broker=self.broker,
                trust_catalogue=self.catalogue,
                deployment=self.deployment,
                security_policy=self.policy,
                expected_scope=self.scope,
            )

        self.assertIs(broker, self.broker)
        self.assertIs(report, expected)
        kwargs = verify.call_args.kwargs
        self.assertIs(kwargs["trust_catalogue"], self.catalogue)
        self.assertIs(kwargs["deployment"], self.deployment)
        self.assertIs(kwargs["security_policy"], self.policy)
        self.assertIs(kwargs["expected_scope"], self.scope)
        self.assertRegex(kwargs["expected_nonce"], r"^[A-Za-z0-9_-]{32,128}$")

    def test_host_launch_port_reuses_exact_pins_for_each_ready_check(self):
        with patch(
            "l01.host_broker.verify_production_broker_ready",
            return_value={"ready": True, "code": "OK"},
        ) as verify:
            port = HostLaunchBrokerPort(
                self.broker,
                trust_catalogue=self.catalogue,
                deployment=self.deployment,
                security_policy=self.policy,
                expected_scope=self.scope,
            )
            report = port.production_ready_report()

        self.assertTrue(report["ready"])
        kwargs = verify.call_args.kwargs
        self.assertIs(kwargs["trust_catalogue"], self.catalogue)
        self.assertIs(kwargs["deployment"], self.deployment)
        self.assertIs(kwargs["security_policy"], self.policy)
        self.assertIs(kwargs["expected_scope"], self.scope)

    def test_base_worker_forwards_same_pins_into_host_launch_port(self):
        config = {
            "_production_trust_catalogue": self.catalogue,
            "_production_deployment": self.deployment,
            "_production_security_policy": self.policy,
            "_production_expected_scope": self.scope,
        }
        with tempfile.TemporaryDirectory() as root, patch(
            "agenthub_workers.base.HostLaunchBrokerPort"
        ) as port:
            BaseWorkerAdapter(config, self.broker, root)

        kwargs = port.call_args.kwargs
        self.assertIs(kwargs["trust_catalogue"], self.catalogue)
        self.assertIs(kwargs["deployment"], self.deployment)
        self.assertIs(kwargs["security_policy"], self.policy)
        self.assertIs(kwargs["expected_scope"], self.scope)

    def test_prepare_config_preserves_exact_pins_for_worker_adapter(self):
        config = {
            "test_only": False,
            "execution_tier": ExecutionTier.REAL_LOW_PRIVILEGE.value,
            "model": "synthetic-model",
        }
        project = Path(tempfile.gettempdir())
        with patch.object(l01_bridge, "_project", return_value=project), \
             patch.object(l01_bridge, "_project_inputs", side_effect=lambda _p, items: items), \
             patch.object(l01_bridge, "_worker_config", return_value=config), \
             patch.object(l01_bridge, "_resolve_broker",
                          return_value=(self.broker, {"ready": True})), \
             patch.object(l01_bridge, "_adapter", return_value=object()):
            result = l01_bridge._prepare_config_and_adapter(
                {
                    "client_id": "codex",
                    "execution_tier": ExecutionTier.REAL_LOW_PRIVILEGE.value,
                    "inputs": [],
                    "expected_artifacts": ["result.txt"],
                },
                broker=self.broker,
                require_gate=False,
                trust_catalogue=self.catalogue,
                deployment=self.deployment,
                security_policy=self.policy,
                expected_scope=self.scope,
            )

        returned_config = result[4]
        self.assertIs(returned_config["_production_trust_catalogue"], self.catalogue)
        self.assertIs(returned_config["_production_deployment"], self.deployment)
        self.assertIs(returned_config["_production_security_policy"], self.policy)
        self.assertIs(returned_config["_production_expected_scope"], self.scope)

    def test_doctor_forwards_pins_and_sets_worker_config(self):
        config = {
            "test_only": False,
            "execution_tier": ExecutionTier.REAL_LOW_PRIVILEGE.value,
            "state_root": tempfile.gettempdir(),
        }
        adapter = type("Adapter", (), {"doctor": lambda _self: {"status": "READY"}})()
        with patch.object(l01_bridge, "_worker_config", return_value=config), \
             patch.object(l01_bridge, "_resolve_broker",
                          return_value=(self.broker, {"ready": True})) as resolve, \
             patch.object(l01_bridge, "_adapter", return_value=adapter), \
             patch.object(l01_bridge.provider_discovery, "discover_codex_cli",
                          return_value={"status": "AVAILABLE"}):
            report = l01_bridge.doctor(
                tempfile.gettempdir(),
                "codex",
                broker=self.broker,
                trust_catalogue=self.catalogue,
                deployment=self.deployment,
                security_policy=self.policy,
                expected_scope=self.scope,
            )

        self.assertEqual(report["status"], "READY")
        kwargs = resolve.call_args.kwargs
        self.assertIs(kwargs["trust_catalogue"], self.catalogue)
        self.assertIs(kwargs["deployment"], self.deployment)
        self.assertIs(kwargs["security_policy"], self.policy)
        self.assertIs(kwargs["expected_scope"], self.scope)
        self.assertIs(config["_production_security_policy"], self.policy)
        self.assertIs(config["_production_expected_scope"], self.scope)


if __name__ == "__main__":
    unittest.main()
