"""Security tier separation and externally pinned Host READY checks."""

from __future__ import annotations

import unittest
import sys
from unittest.mock import patch

from agenthub_workers.broker_port import HostLaunchBrokerPort
from l01 import host_broker


class _SelfAttestingBroker:
    is_host_broker = True
    test_only = False
    supports_real_mode = True

    def __init__(self):
        self._fingerprint = "a" * 64

    def doctor(self):
        document = {
            "schema": host_broker.PRODUCTION_DOCTOR_SCHEMA,
            "status": "READY",
            "test_only": False,
            "protocol_test_only": False,
            "supports_real_mode": True,
            "execution_mode": "PRODUCTION_ISOLATED",
            "host_fact_verification": "VERIFIED",
            "isolation_claim": "VERIFIED_OS_ISOLATION",
            "key_provider_kind": "windows-cng-p256",
            "blockers": [],
            "observations": {
                "host": {"sid": "S-1-5-21-1-2-3-1001"},
                "isolation": {
                    "executor_sid": "S-1-5-21-1-2-3-1002",
                    "file_canary_verified": True,
                    "network_canary_verified": True,
                },
                "service": {"matches_current_process": True},
                "host_key": {"non_exportable": True, "fingerprint": self._fingerprint},
                "journal": {"valid": True},
            },
        }
        digest = host_broker.canonical_doctor_digest(document)
        document["ready_attestation"] = {
            "schema": host_broker.PRODUCTION_READY_PROOF_SCHEMA,
            "host_key_fingerprint": self._fingerprint,
            "doctor_digest": digest,
            "signature_hex": "00",
        }
        return document

    def verify_ready_proof(self, _document):
        # This is the vulnerable self-assertion the production gate must ignore.
        return True


class _LocalOwnerBroker:
    is_host_broker = True
    test_only = False
    supports_real_mode = True

    def doctor(self):
        return {
            "status": "READY",
            "test_only": False,
            "protocol_test_only": False,
            "trust_profile": "LOCAL_TRUSTED_OWNER",
            "execution_mode": "LOCAL_TRUSTED_OWNER",
            "host_fact_verification": "VERIFIED",
            "key_provider_kind": "windows_dpapi",
            "isolation_claim": "LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX",
        }


class ExecutionTierTests(unittest.TestCase):
    def test_self_attested_ready_is_not_production_ready_without_pinned_trust(self):
        broker = _SelfAttestingBroker()
        report = host_broker.verify_production_broker_ready(broker)
        self.assertFalse(report["ready"])
        self.assertIn("EXTERNAL_HOST_TRUST_REQUIRED", report["blockers"])
        port_report = HostLaunchBrokerPort(broker).production_ready_report()
        self.assertFalse(port_report["ready"])

    def test_execution_tiers_have_separate_safety_contracts(self):
        from agenthub_workers.security_tier import ExecutionTier, tier_contract

        local = tier_contract(ExecutionTier.LOCAL_TRUSTED_OWNER)
        production = tier_contract(ExecutionTier.REAL_LOW_PRIVILEGE)
        synthetic = tier_contract(ExecutionTier.TEST_ONLY)

        self.assertFalse(local["production_eligible"])
        self.assertTrue(local["not_a_sandbox"])
        self.assertEqual(local["execution_mode"], "LOCAL_TRUSTED_OWNER")
        self.assertTrue(production["requires_external_ready_attestation"])
        self.assertTrue(production["requires_launch_fact_verification"])
        self.assertFalse(synthetic["production_eligible"])

    def test_tier_is_bound_into_launch_request_hash(self):
        from agenthub_workers.broker_port import build_launch_request

        task = {
            "client_id": "codex", "task_id": "t", "plan_id": "p",
            "step_id": "s", "run_id": "r", "attempt_id": "a",
        }
        request = build_launch_request(
            task, adapter_id="codex", argv=["codex"], cwd=".", env={},
            timeout_seconds=10, prompt_sha256="0" * 64,
            input_manifest_sha256="1" * 64,
            budget={"unit": "launches", "max_launches": 1},
            execution_tier="LOCAL_TRUSTED_OWNER",
        )
        self.assertEqual(request["execution_tier"], "LOCAL_TRUSTED_OWNER")
        self.assertFalse(request["production_eligible"])
        self.assertTrue(request["request_sha256"])

    def test_local_owner_request_requires_a_real_tty(self):
        import tempfile
        from pathlib import Path
        from agenthub_workers.broker_port import build_launch_request

        broker = _LocalOwnerBroker()
        request = build_launch_request(
            {"client_id": "codex", "task_id": "t", "plan_id": "p",
             "step_id": "s", "run_id": "r", "attempt_id": "att-1"},
            adapter_id="codex", argv=["codex"], cwd=".", env={},
            timeout_seconds=10, prompt_sha256="0" * 64,
            input_manifest_sha256="1" * 64,
            budget={"unit": "launches", "max_launches": 1},
            execution_tier="LOCAL_TRUSTED_OWNER",
        )
        with tempfile.TemporaryDirectory() as td:
            port = HostLaunchBrokerPort(broker, data_root=Path(td))
            with patch.object(sys.stdin, "isatty", return_value=False):
                with self.assertRaises(Exception) as caught:
                    port._admit(request)
        self.assertEqual(getattr(caught.exception, "code", None), "TTY_REQUIRED")

    def test_codex_is_explicitly_supported_but_never_auto_routed(self):
        from agenthub_workers.adapters.codex import CodexExecAdapter

        self.assertTrue(CodexExecAdapter.supported)
        self.assertFalse(CodexExecAdapter.auto_dispatch_candidate)


if __name__ == "__main__":
    unittest.main()
