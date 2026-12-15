# -*- coding: utf-8 -*-
"""PERSONAL_LOCAL 策略与客户端交接测试（纯配置 + 内存桩，不连接真实模型）。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import _test_support as support

pl = support.personal_local


def _policy_doc(**overrides):
    doc = json.loads((support.ROOT / "configs" / "personal_local.json").read_text(
        encoding="utf-8"))
    doc.update(overrides)
    return doc


class TestPersonalLocalPolicy(unittest.TestCase):
    def setUp(self):
        self.doc = _policy_doc()
        self.policy = pl.PersonalLocalPolicy(self.doc)

    def test_approved_clients_allowed(self):
        for client_id in ("opencode-cli", "opencode-cli-b", "doubao-cli",
                          "workbuddy-manual"):
            with self.subTest(client_id=client_id):
                self.assertIsNone(self.policy.assert_allowed(client_id))

    def test_codex_is_forbidden(self):
        with self.assertRaises(PermissionError) as ctx:
            self.policy.assert_allowed("codex")
        self.assertIn("forbidden", str(ctx.exception))

    def test_other_forbidden_entries_rejected(self):
        for client_id in ("competition_platform", "credential_read",
                          "system_permission_change", "cross_account_access"):
            with self.subTest(client_id=client_id):
                with self.assertRaises(PermissionError):
                    self.policy.assert_allowed(client_id)

    def test_unapproved_client_rejected(self):
        for client_id in ("workbuddy-acp", "unknown-client"):
            with self.subTest(client_id=client_id):
                with self.assertRaises(PermissionError) as ctx:
                    self.policy.assert_allowed(client_id)
                self.assertIn("not approved", str(ctx.exception))

    def test_manual_handoff_flag(self):
        self.assertTrue(self.policy.is_manual("workbuddy-manual"))
        self.assertFalse(self.policy.is_manual("opencode-cli"))
        self.assertFalse(self.policy.is_manual("doubao-cli"))

    def test_describe_exposes_asserted_sets(self):
        described = self.policy.describe()
        self.assertEqual(described["asserted_allowed"], sorted(self.policy.allowed))
        self.assertEqual(described["asserted_forbidden"], sorted(self.policy.forbidden))

    def test_wrong_mode_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            pl.PersonalLocalPolicy(_policy_doc(mode="TEST_ONLY"))
        self.assertIn("PERSONAL_LOCAL", str(ctx.exception))

    def test_dispatch_requirements_rejected(self):
        cases = []
        for key in ("requires_host_launch_broker", "requires_verified_host_launch_fact"):
            doc = _policy_doc()
            doc["dispatch"] = dict(doc["dispatch"])
            doc["dispatch"].pop(key)
            cases.append(doc)
        doc = _policy_doc()
        doc["dispatch"] = dict(doc["dispatch"], max_launches_per_attempt=2)
        cases.append(doc)
        for index, doc in enumerate(cases):
            with self.subTest(index=index):
                with self.assertRaises(ValueError):
                    pl.PersonalLocalPolicy(doc)


class TestClientConfig(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clients = pl.load_clients()

    def test_opencode_cli_b_merges_executable_profile(self):
        config = pl.build_client_config(self.clients, "opencode-cli-b")
        base = self.clients["opencode"]
        self.assertEqual(config["adapter_kind"], "opencode-cli")
        self.assertEqual(config["model"], "opencode/hy4-flash-free")
        for key in ("executable", "executable_sha256", "version", "argv_prefix",
                    "agent", "timeout_seconds", "max_launches", "retry",
                    "env_allowlist"):
            with self.subTest(key=key):
                self.assertEqual(config[key], base[key])
        self.assertIs(config["enabled"], True)

    def test_doubao_cli_merges_executable_profile(self):
        config = pl.build_client_config(self.clients, "doubao-cli")
        self.assertEqual(config["effort"], "low")
        self.assertEqual(config["permission_mode"], "ask_always")
        self.assertEqual(config["model"], "seed-lite-7b")
        self.assertEqual(config["executable"], self.clients["doubao"]["executable"])

    def test_non_cli_client_has_no_executable_profile(self):
        config = pl.build_client_config(self.clients, "workbuddy-manual")
        self.assertNotIn("executable", config)
        self.assertIs(config["enabled"], True)

    def test_enabled_is_normalized_to_strict_bool(self):
        clients = json.loads(json.dumps(self.clients))
        clients["clients"]["opencode-cli"]["enabled"] = "true"
        config = pl.build_client_config(clients, "opencode-cli")
        self.assertIs(config["enabled"], False)


class TestCreatePersonalLocalAdapter(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state_root = Path(self._tmp.name) / "state"
        self.clients = pl.load_clients()
        self.policy = pl.PersonalLocalPolicy(_policy_doc())
        self.broker = support.FakeHostBroker()

    def tearDown(self):
        self._tmp.cleanup()

    def _create(self, client_id, clients=None, policy=None):
        return pl.create_personal_local_adapter(
            client_id, clients or self.clients, policy or self.policy,
            self.broker, self.state_root)

    def test_opencode_cli_b_constructed_with_dedicated_identity(self):
        adapter = self._create("opencode-cli-b")
        self.assertIsInstance(adapter, support.OpenCodeWorkerAdapter)
        self.assertEqual(adapter.adapter_id, "opencode-cli-b-adapter")
        self.assertEqual(adapter.client_id, "opencode-cli-b")
        self.assertEqual(adapter.config["model"], "opencode/hy4-flash-free")
        self.assertEqual(adapter.config["executable"], self.clients["opencode"]["executable"])
        self.assertIsInstance(adapter._broker.broker, support.FakeHostBroker)

    def test_opencode_cli_uses_registry_default_identity(self):
        adapter = self._create("opencode-cli")
        self.assertIsInstance(adapter, support.OpenCodeWorkerAdapter)
        self.assertEqual(adapter.adapter_id, "opencode-cli-adapter")
        self.assertEqual(adapter.client_id, "opencode-cli")

    def test_workbuddy_manual_is_manual_adapter(self):
        adapter = self._create("workbuddy-manual")
        self.assertIsInstance(adapter, support.WorkBuddyManualAdapter)
        self.assertTrue(self.policy.is_manual(adapter.client_id))

    def test_codex_is_blocked_before_adapter_creation(self):
        with self.assertRaises(PermissionError):
            self._create("codex")

    def test_disabled_client_is_blocked_after_policy_check(self):
        clients = {"clients": {
            "workbuddy-acp": {"adapter_kind": "workbuddy-acp", "enabled": False,
                              "reason_code": "ACP_INITIALIZE_UNPROVEN"}}}
        policy = pl.PersonalLocalPolicy(
            _policy_doc(allowed_adapters=["workbuddy-acp"]))
        with self.assertRaises(PermissionError) as ctx:
            self._create("workbuddy-acp", clients=clients, policy=policy)
        self.assertIn("client is disabled", str(ctx.exception))


class TestUnavailableHandoffs(unittest.TestCase):
    def test_real_config_keeps_explicit_human_handoffs(self):
        config = pl.load_clients()
        handoffs = pl.unavailable_handoffs(config)
        self.assertEqual(set(handoffs), {
            "workbuddy-acp", "workbuddy-cn", "workbuddy-cn-http", "workbuddy-intl",
            "antigravity-local", "antigravity-local-claude",
            "antigravity-cli", "antigravity-cli-test",
            "antigravity-cli-complex", "antigravity-cli-review",
        })
        for entry in handoffs.values():
            self.assertIs(entry["automatic_dispatch"], False)
        self.assertEqual(handoffs["workbuddy-acp"], {
            "reason_code": "ACP_INITIALIZE_UNPROVEN",
            "handoff": "workbuddy-manual",
            "automatic_dispatch": False,
        })
        self.assertEqual(handoffs["workbuddy-cn"], {
            "reason_code": "MANUAL_REQUIRED",
            "handoff": "workbuddy-manual",
            "automatic_dispatch": False,
        })
        workbuddy_cn = config["clients"]["workbuddy-cn"]
        self.assertIs(workbuddy_cn["enabled"], False)
        self.assertEqual(workbuddy_cn["availability"], "MANUAL_REQUIRED")
        self.assertEqual(workbuddy_cn["model"], "UNKNOWN")
        self.assertEqual(workbuddy_cn["quota_state"], "UNKNOWN")
        codex = config["clients"]["codex"]
        self.assertIs(codex["enabled"], True)
        for key in ("auto_dispatch_candidate", "real_mode", "real_preflight_approved"):
            self.assertIs(codex[key], False)
        self.assertEqual(codex["reason_code"], "OWNER_APPROVAL_REQUIRED")

    def test_default_reason_and_handoff(self):
        clients = {"clients": {"mystery": {"adapter_kind": "mystery", "enabled": False}}}
        self.assertEqual(pl.unavailable_handoffs(clients), {
            "mystery": {"reason_code": "CLIENT_UNAVAILABLE",
                        "handoff": "manual_review",
                        "automatic_dispatch": False},
        })

    def test_enabled_clients_are_not_handoffs(self):
        clients = {"clients": {"ok": {"adapter_kind": "opencode-cli", "enabled": True}}}
        self.assertEqual(pl.unavailable_handoffs(clients), {})


if __name__ == "__main__":
    unittest.main()
