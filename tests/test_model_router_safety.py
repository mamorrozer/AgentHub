# -*- coding: utf-8 -*-
"""Regression tests for the model-router safety invariants.

These tests lock in the fail-closed behaviour a multi-provider rollout depends
on: unverified providers are never auto-routed, secrets are refused, execution
must be separately verified, Codex stays explicit-only and no automatic retry
is possible.  They never read a credential and never make a live provider call.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agenthub_model_router import catalog, gate, policy, resources  # noqa: E402


def _min_service() -> dict:
    return {
        "channel_id": "claude", "model_id": "claude-sonnet-4-6",
        "client_id": "antigravity-cli", "channel_kind": "CLI",
    }


class RouterPolicySafetyTests(unittest.TestCase):
    def test_default_policy_forbids_automatic_retry(self) -> None:
        doc = policy.load()
        self.assertTrue(doc["limits"]["no_auto_retry"])
        self.assertFalse(doc["defaults"]["auto_retry_on_block"])

    def test_default_policy_requires_verified_execution(self) -> None:
        doc = policy.load()
        self.assertTrue(doc["defaults"]["execution_verified_required"])

    def test_cost_order_is_free_first_unknown_last(self) -> None:
        doc = policy.load()
        self.assertEqual(doc["selection"]["cost_order"],
                         ["FREE", "SUBSCRIBED", "PAYG", "UNKNOWN"])

    def test_codex_remains_explicit_only(self) -> None:
        doc = policy.load()
        self.assertIn("codex", doc["selection"]["explicit_only_clients"])

    def test_policy_refuses_to_disable_no_auto_retry(self) -> None:
        with self.assertRaises(policy.PolicyError):
            policy._validate({"schema": policy.SCHEMA, "version": "1.0.0",
                              "defaults": {}, "complexity": {},
                              "capabilities": {},
                              "limits": {"max_launches_per_task": 2,
                                         "max_launches_per_service_per_task": 1,
                                         "max_project_launches_per_hour": 20,
                                         "hard_cap_per_request": 4,
                                         "no_auto_retry": False},
                              "pool": {}, "budget": {},
                              "selection": {"cost_order": ["FREE", "SUBSCRIBED",
                                                          "PAYG", "UNKNOWN"],
                                            "tie_break": [],
                                            "explicit_only_clients": ["codex"],
                                            "explicit_only_channels": []},
                              "integration": {}}, ["test"])


class CatalogSafetyTests(unittest.TestCase):
    def test_normalize_defaults_unverified_auth_and_execution(self) -> None:
        item = catalog.normalize(_min_service(), source="test")
        self.assertEqual(item["auth"]["state"], resources.AUTH_UNVERIFIED)
        self.assertFalse(item["execution"]["verified"])

    def test_normalize_never_promotes_auth_without_evidence(self) -> None:
        service = _min_service()
        service["auth"] = {"state": "UNVERIFIED"}
        item = catalog.normalize(service, source="test")
        self.assertEqual(item["auth"]["state"], resources.AUTH_UNVERIFIED)

    def test_normalize_refuses_credential_shaped_fields(self) -> None:
        service = _min_service()
        service["auth"] = {"state": "UNVERIFIED", "api_key": "not-a-real-key"}
        with self.assertRaises(catalog.CatalogError):
            catalog.normalize(service, source="test")

    def test_catalog_load_keeps_unverified_service_blocked_source(self) -> None:
        doc = catalog.load(services=[_min_service()])
        self.assertEqual(doc["counts"]["services"], 1)
        item = doc["services"][0]
        self.assertEqual(item["auth"]["state"], resources.AUTH_UNVERIFIED)
        self.assertFalse(item["execution"]["verified"])


class GateSafetyTests(unittest.TestCase):
    def _candidate(self, service):
        doc = catalog.load(services=[service])
        return doc["services"][0]

    def _evaluate(self, service, *, explicit=False, task=None):
        item = self._candidate(service)
        pol = policy.load()
        budget_state = {"currency": "CNY", "limit": None, "spent": {"value": None},
                        "remaining": None, "remaining_known": False,
                        "reason": "LIMIT_OR_SPENT_UNKNOWN"}
        return gate.evaluate(item, task=task or {}, policy=pol,
                             budget_state=budget_state, explicit=explicit)

    def test_unverified_provider_is_never_auto_eligible(self) -> None:
        decision = self._evaluate(_min_service())
        self.assertEqual(decision["decision"], "BLOCKED")
        self.assertFalse(decision["auto_eligible"])
        codes = {item["code"] for item in decision["blocks"]}
        self.assertIn("MODEL_ROUTER_AUTH_UNVERIFIED", codes)
        self.assertIn("MODEL_ROUTER_EXECUTION_NOT_VERIFIED", codes)

    def test_verified_auth_without_execution_evidence_stays_blocked(self) -> None:
        service = _min_service()
        service["auth"] = {"state": "VERIFIED"}
        service["quota"] = {"source": "SUBSCRIPTION", "remaining": 1000,
                            "limit": 1000}
        service["price"] = {"model": "SUBSCRIPTION_INCLUDED", "verified": True,
                            "currency": "CNY"}
        service["availability"] = "AVAILABLE"
        decision = self._evaluate(service)
        self.assertEqual(decision["decision"], "BLOCKED")
        codes = {item["code"] for item in decision["blocks"]}
        self.assertIn("MODEL_ROUTER_EXECUTION_NOT_VERIFIED", codes)
        self.assertFalse(decision["auto_eligible"])

    def test_prior_failed_attempt_forbids_automatic_retry(self) -> None:
        service = _min_service()
        service["auth"] = {"state": "VERIFIED"}
        service["quota"] = {"source": "SUBSCRIPTION", "remaining": 1000,
                            "limit": 1000}
        service["price"] = {"model": "SUBSCRIPTION_INCLUDED", "verified": True,
                            "currency": "CNY"}
        service["availability"] = "AVAILABLE"
        service["execution"] = {"verified": True}
        decision = self._evaluate(service, task={"prior_status": "FAILED"})
        codes = {item["code"] for item in decision["blocks"]}
        self.assertIn("MODEL_ROUTER_NO_AUTO_RETRY", codes)
        self.assertFalse(decision["auto_eligible"])


if __name__ == "__main__":
    unittest.main()
