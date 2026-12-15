from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agenthub_workers import model_routing


class R17CarbonRoutingTests(unittest.TestCase):
    def test_defaults_and_escalation_ladders_exclude_carbon(self) -> None:
        self.assertEqual(
            model_routing.DEFAULT_TIER_MODELS["antigravity-cli"]["lightweight"],
            "gemini-4-neon-medium",
        )
        for provider, tiers in model_routing.DEFAULT_TIER_MODELS.items():
            for tier, model_id in tiers.items():
                self.assertNotIn(
                    "carbon",
                    model_id.lower(),
                    f"DEFAULT_TIER_MODELS[{provider!r}][{tier!r}] must not contain carbon",
                )

        for provider, ladder in model_routing.ESCALATION_LADDERS.items():
            for model_id in ladder:
                self.assertNotIn(
                    "carbon",
                    model_id.lower(),
                    f"ESCALATION_LADDERS[{provider!r}] must not contain carbon",
                )

    def test_auto_routing_across_roles_never_selects_carbon(self) -> None:
        healthy_quota = {
            "status": "ok",
            "gemini": {"remaining_pct": 90.0},
            "claude_gpt": {"remaining_pct": 90.0},
        }
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            for role in ("add_tests", "docs", "format", "log_summary", "coding", "targeted_fix", "review"):
                for model_arg in ("auto", "", None):
                    res = model_routing.resolve_provider_and_model(
                        project=proj,
                        provider="auto",
                        model=model_arg,
                        role=role,
                        live_quota=healthy_quota,
                    )
                    self.assertTrue(res["ok"], res)
                    self.assertNotIn("carbon", res["model"].lower())
                    if role in model_routing.LIGHTWEIGHT_ROLES:
                        self.assertEqual(res["model"], "gemini-4-neon-medium")

    def test_auto_routing_guards_against_router_returning_carbon(self) -> None:
        healthy_quota = {
            "status": "ok",
            "gemini": {"remaining_pct": 90.0},
            "claude_gpt": {"remaining_pct": 90.0},
        }
        fake_routed = {
            "agent": "antigravity",
            "model": "gemini-4-carbon-medium",
            "selection_source": "model_router",
            "model_router": {
                "decision": "ALLOW_AUTO",
                "code": "ROUTER_OK",
                "active": True,
                "applied": True,
                "reasons": [],
            },
        }
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            with patch("agenthub_model_router.integration.apply_routing_decision", return_value=fake_routed):
                for prov in ("auto", "antigravity-cli"):
                    res = model_routing.resolve_provider_and_model(
                        project=proj,
                        provider=prov,
                        model="auto",
                        role="docs",
                        live_quota=healthy_quota,
                    )
                    self.assertTrue(res["ok"], res)
                    self.assertEqual(res["model"], "gemini-4-neon-medium")
                    self.assertNotIn("carbon", res["model"].lower())

    def test_escalation_never_returns_carbon(self) -> None:
        allowed_with_carbon = {
            "gemini-4-carbon-medium",
            "gemini-4-hydrogen-medium",
            "gemini-4-neon-medium",
            "claude-sonnet-5-5-medium",
            "gemini-4-hydrogen-high",
        }
        for current in (
            "gemini-4-carbon-medium",
            "gemini-4-hydrogen-medium",
            "gemini-4-neon-medium",
            "claude-sonnet-5-5-medium",
            "unknown-model",
        ):
            nxt = model_routing.next_escalation_model(
                "antigravity-cli",
                current,
                allowed_models=allowed_with_carbon,
            )
            if nxt is not None:
                self.assertNotIn("carbon", nxt.lower())

        self.assertEqual(
            model_routing.next_escalation_model("antigravity-cli", "gemini-4-hydrogen-medium"),
            "gemini-4-neon-medium",
        )

    def test_explicit_carbon_pin_preserves_existing_api_semantics(self) -> None:
        healthy_quota = {
            "status": "ok",
            "gemini": {"remaining_pct": 90.0},
            "claude_gpt": {"remaining_pct": 90.0},
        }
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            res = model_routing.resolve_provider_and_model(
                project=proj,
                provider="antigravity-cli",
                model="gemini-4-carbon-medium",
                role="docs",
                live_quota=healthy_quota,
            )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["provider"], "antigravity-cli")
        self.assertEqual(res["model"], "gemini-4-carbon-medium")
        self.assertEqual(res["model_router"]["selection_source"], "explicit")


if __name__ == "__main__":
    unittest.main()
