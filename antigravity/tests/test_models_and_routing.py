# -*- coding: utf-8 -*-
"""Offline unit tests for model catalog, routing profiles, and telemetry honesty."""
from __future__ import annotations

import unittest

import _test_support  # noqa: F401

from antigravity_worker.models import AntigravityModelCatalog, resolve_model_config
from antigravity_worker.routing import ModelRouter, build_model_telemetry, resolve_route


class TestModelsAndRouting(unittest.TestCase):
    def test_forbids_codex_and_paid_overages(self):
        for bad in ("codex", "gpt-5", "o3-mini", "openai/gpt-4o"):
            with self.assertRaises(ValueError) as ctx:
                resolve_model_config({"model": bad})
            self.assertIn("CODEX_DISABLED", str(ctx.exception))

        with self.assertRaises(ValueError) as ctx:
            resolve_model_config({"allow_paid_overages": True})
        self.assertIn("PAID_OVERAGE_FORBIDDEN", str(ctx.exception))

    def test_everyday_routing_profiles_avoid_premium_opus(self):
        discovered = [
            "gemini-4-hydrogen-medium",
            "gemini-4-hydrogen-high",
            "gemini-4-neon-medium",
            "claude-sonnet-5-5-medium",
            "claude-opus-5-5-high",
        ]
        router = ModelRouter({}, discovered_models=discovered)
        matrix = router.matrix()
        self.assertEqual(matrix["fast_implementation"]["model_id"], "gemini-4-hydrogen-medium")
        self.assertEqual(matrix["complex_coding"]["model_id"], "gemini-4-neon-medium")
        self.assertEqual(matrix["independent_review"]["model_id"], "claude-sonnet-5-5-medium")
        self.assertEqual(matrix["testing_and_repair"]["model_id"], "gemini-4-hydrogen-high")
        # Cross-family switch when implemented by Claude
        alt = router.route("independent_review", implemented_by_family="claude")
        self.assertEqual(alt["model_id"], "gemini-4-neon-medium")
        # No profile defaults to Opus or paid overage
        for prof in matrix.values():
            self.assertNotIn("opus", prof["model_id"])
            self.assertFalse(prof["paid_overage_enabled"])

    def test_telemetry_keeps_unknown_separate(self):
        t1 = build_model_telemetry("gemini-4-hydrogen-medium", None)
        self.assertEqual(t1["requested_model"], "gemini-4-hydrogen-medium")
        self.assertEqual(t1["reported_model"], "unknown")
        self.assertFalse(t1["model_reported"])
        self.assertIsNone(t1["model_matched"])

        t2 = build_model_telemetry("gemini-4-neon-medium", "flash")
        self.assertEqual(t2["requested_model"], "gemini-4-neon-medium")
        self.assertEqual(t2["reported_model"], "flash")
        self.assertTrue(t2["model_reported"])
        self.assertFalse(t2["model_matched"])


if __name__ == "__main__":
    unittest.main()
