"""Owner model policy tests: no real provider calls."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agenthub_workers import model_routing as routing, trust_policy
from agenthub_model_router import integration


class NeonPolicyTests(unittest.TestCase):
    def test_lightweight_and_escalation(self):
        self.assertEqual(routing.DEFAULT_TIER_MODELS["antigravity-cli"]["lightweight"], "gemini-4-neon-medium")
        self.assertEqual(routing.next_escalation_model("antigravity-cli", "gemini-4-neon-medium"), "gemini-4-hydrogen-medium")
        self.assertFalse(any("carbon" in m for m in routing.ESCALATION_LADDERS["antigravity-cli"]))
        self.assertFalse(any("carbon" in m for m in trust_policy.DEFAULT_AUTO_ALLOW_MODELS["antigravity-cli"]))

    def test_explicit_carbon_is_blocked_before_quota_fetch(self):
        with tempfile.TemporaryDirectory() as td, patch.object(
            integration, "apply_routing_decision",
            side_effect=lambda base, *a, **kw: dict(base, model_router={"applied": False}),
        ), patch("agenthub_workers.agy_quota.get_live_quota") as fetch:
            for model in ("gemini-4-carbon-low", "gemini-4-carbon-medium", "gemini-4-carbon-high"):
                with self.subTest(model=model):
                    result = routing.resolve_provider_and_model(
                        project=Path(td), provider="antigravity-cli", model=model,
                        role="docs", force_override=True,
                    )
                    self.assertTrue(result["blocked"], result)
                    self.assertEqual(result["reason_code"], "CARBON_MODEL_DISABLED")
            fetch.assert_not_called()

    def test_router_cannot_select_carbon(self):
        with tempfile.TemporaryDirectory() as td, patch.object(
            integration, "apply_routing_decision",
            return_value={"agent": "antigravity", "model": "gemini-4-carbon-medium",
                          "model_router": {"applied": True}},
        ), patch("agenthub_workers.agy_quota.get_live_quota") as fetch:
            result = routing.resolve_provider_and_model(
                project=Path(td), provider="auto", model="auto", role="docs",
            )
            self.assertTrue(result["blocked"], result)
            self.assertEqual(result["reason_code"], "CARBON_MODEL_DISABLED")
            fetch.assert_not_called()

