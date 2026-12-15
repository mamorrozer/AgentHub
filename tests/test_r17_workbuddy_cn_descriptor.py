"""Tests for R17-A05 WorkBuddy CN fail-closed candidate descriptor."""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT_INTEGRATION_SRC = ROOT / "adapters" / "client_integration" / "src"
if str(CLIENT_INTEGRATION_SRC) not in sys.path:
    sys.path.insert(0, str(CLIENT_INTEGRATION_SRC))

from client_integration.personal_local import (  # noqa: E402
    build_client_config,
    load_clients,
    unavailable_handoffs,
)

CN_CONFIG_PATH = ROOT / "adapters" / "client_integration" / "configs" / "workbuddy-cn.service.json"
INTL_CONFIG_PATH = ROOT / "adapters" / "client_integration" / "configs" / "workbuddy-intl.service.json"


class WorkBuddyCnDescriptorTests(unittest.TestCase):
    def _load_cn_doc(self) -> dict:
        return json.loads(CN_CONFIG_PATH.read_text(encoding="utf-8"))

    def test_json_parseable_and_schema_consistent(self) -> None:
        doc = self._load_cn_doc()
        self.assertEqual(doc["schema"], "agenthub.client-service/1")
        self.assertEqual(doc["profile"], "PERSONAL_LOCAL")
        self.assertIn("workbuddy-cn", doc["clients"])
        entry = doc["clients"]["workbuddy-cn"]
        self.assertEqual(entry["client_id"], "workbuddy-cn")
        self.assertEqual(entry["region"], "CN")

        clients = load_clients()
        self.assertIn("workbuddy-cn", clients["clients"])
        built = build_client_config(clients, "workbuddy-cn")
        self.assertIs(built["enabled"], False)

        handoffs = unavailable_handoffs(clients)
        self.assertIn("workbuddy-cn", handoffs)
        self.assertIs(handoffs["workbuddy-cn"]["automatic_dispatch"], False)
        self.assertEqual(handoffs["workbuddy-cn"]["handoff"], "workbuddy-manual")

    def test_fail_closed_defaults_and_surface_separation(self) -> None:
        entry = self._load_cn_doc()["clients"]["workbuddy-cn"]
        self.assertIs(entry["enabled"], False)
        self.assertIn(entry["availability"], {"MANUAL_REQUIRED", "UNKNOWN"})
        self.assertIs(entry["cli_available"], False)
        self.assertIs(entry["acp_verified"], False)
        self.assertIs(entry["headless_verified"], False)
        self.assertIs(entry["execution_verified"], False)
        self.assertIs(entry["auto_executable"], False)
        self.assertIs(entry["auto_dispatch_candidate"], False)
        self.assertIs(entry["manual_handoff"], True)
        self.assertIs(entry["real_mode"], False)
        self.assertEqual(entry["real_status"], "NOT_PROVEN")

        surfaces = entry["surfaces"]
        self.assertIs(surfaces["desktop_app"]["implies_cli_or_acp"], False)
        self.assertIs(surfaces["cli"]["available"], False)
        self.assertIs(surfaces["acp"]["verified"], False)
        self.assertIs(surfaces["headless"]["verified"], False)
        self.assertIs(surfaces["model_service"]["verified"], False)
        self.assertIs(surfaces["execution_eligibility"]["auto_executable"], False)
        self.assertIs(surfaces["execution_eligibility"]["execution_verified"], False)

    def test_no_guessed_models_or_zero_quota(self) -> None:
        entry = self._load_cn_doc()["clients"]["workbuddy-cn"]
        raw_lower = json.dumps(entry, ensure_ascii=False).lower()
        for forbidden_model in ("hy4flash", "hy3", "deepseek", "gpt", "claude", "gemini"):
            self.assertNotIn(forbidden_model, raw_lower)

        self.assertEqual(entry["model"], "UNKNOWN")
        self.assertEqual(entry["free_models"], [])
        self.assertEqual(entry["quota_source"], "UNKNOWN")
        self.assertEqual(entry["quota_state"], "UNKNOWN")
        self.assertEqual(entry["quota_remaining"], "UNKNOWN")
        self.assertEqual(entry["quota"]["source"], "UNKNOWN")
        self.assertEqual(entry["quota"]["state"], "UNKNOWN")
        self.assertEqual(entry["quota"]["remaining"], "UNKNOWN")
        self.assertNotEqual(entry["quota_remaining"], 0)
        self.assertNotEqual(entry["quota"]["remaining"], 0)

    def test_no_credentials_or_machine_absolute_paths(self) -> None:
        raw = CN_CONFIG_PATH.read_text(encoding="utf-8")
        self.assertNotRegex(raw, r"[A-Za-z]:[/\\]")
        self.assertNotRegex(raw, r"/(?:Users|home)/")
        lowered = raw.lower()
        for sensitive_key in ("api_key", "apikey", "token", "secret", "password", "proxy", "account_id", "user_id"):
            self.assertNotIn(f'"{sensitive_key}"', lowered)

    def test_intl_config_exists_and_untouched_shape(self) -> None:
        intl = json.loads(INTL_CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertIn("workbuddy-intl", intl["clients"])
        self.assertIs(intl["clients"]["workbuddy-intl"]["enabled"], False)


if __name__ == "__main__":
    unittest.main()
