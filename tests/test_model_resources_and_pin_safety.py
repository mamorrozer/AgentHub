"""Bundled provider declarations and current pins; fully synthetic/offline."""
from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agenthub_model_router import catalog, gate, identity, integration, policy

ROOT = Path(__file__).resolve().parents[1]
GEMINI = {"gemini-4-hydrogen-medium", "gemini-4-neon-medium",
          "gemini-4-neon-high", "gemini-4-carbon-medium"}
PIN = "1E6BC614F11310A6C6E9C6D643D3309F071D7D9F099E7E24C9007F0FEA59E88C"


def read(relative):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


class ProviderResourceTests(unittest.TestCase):
    def setUp(self):
        self.items = catalog.load(root=ROOT, apply_manual=False)["services"]

    def evaluate(self, item, *, explicit=False, acknowledge=False):
        return gate.evaluate(item, task={"acknowledge_unknowns": acknowledge},
                             policy=policy.load(), budget_state={"remaining_known": False},
                             explicit=explicit)

    def test_declared_full_ids_and_adapter_mapping(self):
        self.assertEqual(len(self.items), 7)
        self.assertEqual({x["model_id"] for x in self.items},
                         GEMINI | {"gpt-6.1-sol", "deepseek-flash", "seed-lite-7b"})
        for item in self.items:
            if item["model_id"] in GEMINI:
                self.assertEqual(item["channel_kind"], "CLI")
                self.assertEqual(item["channel_id"], "antigravity-cli")
                self.assertEqual(item["client_id"], "antigravity-cli")
                self.assertEqual(item["execution_agent"], "antigravity")
                self.assertEqual(set(item["capabilities"]), {"text", "code", "review"})
            elif item["client_id"] == "codex":
                self.assertEqual(item["channel_kind"], "CLI")
                self.assertEqual(item["channel_id"], "codex-cli")
                self.assertEqual(item["execution_agent"], "codex")
                self.assertEqual(set(item["capabilities"]), {"text", "code", "review"})
            elif item["client_id"] == "deepseek":
                self.assertEqual(item["channel_id"], "deepseek-cli")
                self.assertEqual(item["execution_agent"], "deepseek")
                self.assertEqual(set(item["capabilities"]), {"text", "code", "review"})
            elif item["client_id"] == "doubao":
                self.assertEqual(item["channel_id"], "doubao-cli")
                self.assertEqual(item["execution_agent"], "doubao")
                self.assertEqual(set(item["capabilities"]), {"text", "code"})
            else:
                self.fail("unexpected bundled service: %r" % (item,))
            self.assertTrue(item["display_name"])

    def test_all_unknown_and_unverified_fields_remain_unknown(self):
        for item in self.items:
            self.assertEqual(item["auth"], {"state": "UNVERIFIED"})
            self.assertEqual(item["quota"], {"source": "UNKNOWN", "sharing": "UNKNOWN",
                                             "remaining": None, "unit": "UNKNOWN"})
            self.assertEqual(item["price"], {"model": "UNKNOWN", "verified": False})
            self.assertEqual(item["execution"], {"verified": False, "auto_executable": False,
                                                 "scope": "NOT_RUN", "evidence": []})
            self.assertIn(item["availability"], {"UNKNOWN", "MANUAL_REQUIRED"})
            self.assertFalse(self.evaluate(item)["auto_eligible"])

    def test_no_secrets_or_family_override_and_full_ids_normalize(self):
        doc = read("config/model_resources.json")
        self.assertEqual(catalog._contains_secret(doc), [])
        for item in doc["services"]:
            self.assertNotIn("model_family", item)
            normalized = catalog.normalize(item)
            self.assertEqual(normalized["model_family"], item["model_id"])
            self.assertEqual(normalized["service_id"], identity.service_id(item["channel_id"], item["model_id"]))
        self.assertEqual(len({x["model_family"] for x in self.items}), 7)

    def test_explicit_choice_cannot_bypass_unverified_execution(self):
        for item in self.items:
            item = copy.deepcopy(item)
            item["auth"] = {"state": "VERIFIED"}
            item["availability"] = "AVAILABLE"
            result = self.evaluate(item, explicit=True, acknowledge=True)
            self.assertEqual(result["decision"], "BLOCKED")
            self.assertIn({"code": "MODEL_ROUTER_EXECUTION_NOT_VERIFIED",
                           "detail": "no verified real execution evidence; scope=NOT_RUN",
                           "severity": "HARD"}, result["blocks"])

    def test_explicit_unknowns_require_confirmation_with_other_gates_satisfied(self):
        for item in self.items:
            item = copy.deepcopy(item)
            item.update(auth={"state": "VERIFIED"}, availability="AVAILABLE",
                        execution={"verified": True, "scope": "SYNTHETIC_FIXTURE_ONLY"})
            result = self.evaluate(item, explicit=True)
            self.assertEqual(result["decision"], "NEEDS_CONFIRMATION")
            self.assertTrue({"MODEL_ROUTER_QUOTA_UNKNOWN", "MODEL_ROUTER_PRICE_UNKNOWN"}
                            <= set(result["confirm_required"]))
            self.assertEqual(self.evaluate(item, explicit=True, acknowledge=True)["decision"], "ALLOW_EXPLICIT")

    def test_codex_never_auto_routes_even_with_synthetic_verified_resources(self):
        item = copy.deepcopy(next(x for x in self.items if x["client_id"] == "codex"))
        item.update(auth={"state": "VERIFIED"}, availability="AVAILABLE",
                    execution={"verified": True, "auto_executable": True, "scope": "SYNTHETIC"},
                    quota={"source": "FREE_TIER", "remaining": 100, "limit": 100},
                    price={"model": "FREE", "verified": True})
        result = self.evaluate(item)
        self.assertFalse(result["auto_eligible"])
        self.assertIn("MODEL_ROUTER_CODEX_REQUIRES_EXPLICIT", {b["code"] for b in result["blocks"]})
        self.assertEqual(self.evaluate(item, explicit=True)["decision"], "ALLOW_EXPLICIT")

    def test_integration_maps_to_allowed_execution_agent(self):
        pol = policy.load()
        self.assertFalse(policy.is_enabled(pol))
        self.assertIn("antigravity", pol["integration"]["allowed_auto_agents"])
        self.assertNotIn("codex", pol["integration"]["allowed_auto_agents"])
        item = next(x for x in self.items if x["model_id"] == "gemini-4-neon-medium")
        # Only the integration mapping is stubbed; no real provider can be launched.
        pol["enabled"] = True
        pol["_opt_in"] = True
        selected = {**item, "resource_class": "FREE"}
        decision = {"decision": "ALLOW_AUTO", "code": "SYNTHETIC", "selected": selected}
        with patch.object(integration.policy_mod, "load", return_value=pol), \
                patch.object(integration.preview_mod, "decide", return_value=decision):
            result = integration.apply_routing_decision({}, {}, project=ROOT)
            self.assertEqual(result["agent"], "antigravity")
            self.assertEqual(result["model"], item["model_id"])
            self.assertTrue(result["model_router"]["applied"])
            selected["execution_agent"] = "antigravity-cli"
            blocked = integration.apply_routing_decision({}, {}, project=ROOT)
            self.assertFalse(blocked["model_router"]["applied"])
            self.assertEqual(blocked["model_router"]["code"], "MODEL_ROUTER_EXECUTION_AGENT_UNSUPPORTED")


class ToolchainPinSafetyTests(unittest.TestCase):
    def test_current_pins_match_and_historical_request_is_unchanged(self):
        clients = read("adapters/client_integration/configs/clients.json")
        antigravity = read("adapters/antigravity/configs/antigravity.json")
        for doc in (clients, antigravity):
            self.assertEqual(doc["antigravity-cli"]["client_version"], "1.5.29")
            self.assertEqual(doc["antigravity-cli"]["executable_sha256"], PIN)
        codex = clients["clients"]["codex"]
        self.assertTrue(codex["enabled"])
        self.assertEqual(codex["execution_tier"], "LOCAL_TRUSTED_OWNER")
        self.assertFalse(codex["real_mode"])
        self.assertFalse(codex["auto_dispatch_candidate"])
        self.assertFalse(antigravity.get("clients", {}).get("codex", {}).get("enabled", False))
        historical = clients["clients"]["antigravity-cli"]
        self.assertEqual(historical["client_version"], "1.5.20")
        self.assertFalse(historical["enabled"])
        self.assertFalse(historical["real_mode"])
        self.assertEqual(historical["real_status"], "NOT_RUN")
        self.assertFalse(historical["live_request_sent"])
        for name in ("antigravity-cli-complex", "antigravity-cli-review", "antigravity-cli-test"):
            self.assertEqual(clients["clients"][name]["client_version"], "1.5.29")
            self.assertFalse(clients["clients"][name]["live_request_sent"])

    def test_registry_pin_mismatch_fails_closed_without_discovery_or_launch(self):
        with patch("personal.runtime.data_root", return_value=ROOT.parent / "synthetic-registry-data"):
            from personal.clients import registry
        fake = Mock()
        fake.discover_antigravity.return_value = {"interfaces": {"agy_cli": {
            "executable": "synthetic-agy.exe", "executable_sha256": "0" * 64}}}
        with patch.object(registry, "_agy_module", return_value=fake), \
                patch.object(registry, "_configured_agy_pin", return_value=PIN.lower()), \
                patch.dict(registry.LAST_BLOCK_REASON, {}, clear=True):
            self.assertEqual(registry._antigravity_state()["status"], "AGY_CLI_SHA_MISMATCH")
            self.assertIsNone(registry._antigravity_command("synthetic prompt", str(ROOT)))
            self.assertIn("AGY_CLI_SHA_MISMATCH", registry.LAST_BLOCK_REASON["antigravity"])
        for call in fake.discover_antigravity.call_args_list:
            self.assertEqual(call.kwargs, {"run_probes": False})


if __name__ == "__main__":
    unittest.main()
