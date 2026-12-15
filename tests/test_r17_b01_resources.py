"""B01 selection using real A02 projections of synthetic local data."""
import copy
import unittest

from agenthub_model_router import resource_binding as rb
from agenthub_orchestration.contracts import ContractValidationError
from agenthub_orchestration.resources import resolve_binding
from tests import test_r17_resource_binding as fixtures


def sample_bindings(client_id="doubao", model_id="seed-lite-7b", **overrides):
    service = fixtures._verified_service(
        client_id=client_id, channel_id="doubao-cli" if client_id == "doubao" else client_id,
        execution_agent=client_id, model_id=model_id, **overrides,
    )
    return rb.build_bindings(
        catalog=[service], registry=fixtures._registry_matrix(),
        clients=fixtures._verified_clients(), quota_policy=fixtures._verified_quota_policy(),
        now=fixtures.NOW,
    )


class BindingResolutionTests(unittest.TestCase):
    def setUp(self):
        self.target = {"client_id": "doubao", "model_id": "seed-lite-7b"}
        self.snapshot = sample_bindings()

    def test_exact_and_unique_with_or_without_service(self):
        original = copy.deepcopy(self.snapshot)
        for service in (None, "doubao-cli/seed-lite-7b"):
            result = resolve_binding(self.snapshot, dict(self.target, service_id=service), test_only=False)
            self.assertEqual(result, self.snapshot["bindings"][0])
        self.assertEqual(original, self.snapshot)

    def test_no_fuzzy_match_or_fallback(self):
        for field, value in (("client_id", "codex"), ("service_id", "seed-lite-7b"),
                             ("model_id", "SEED-LITE-7B"), ("model_id", None)):
            with self.subTest(field=field), self.assertRaises(ContractValidationError):
                resolve_binding(self.snapshot, dict(self.target, **{field: value}), test_only=True)

    def test_multiple_channels_require_service(self):
        second = copy.deepcopy(self.snapshot["bindings"][0])
        second["binding_key"] = second["model_service"]["service_id"] = "other/seed-lite-7b"
        self.snapshot["bindings"].append(second)
        with self.assertRaisesRegex(ContractValidationError, "RESOURCE_AMBIGUOUS"):
            resolve_binding(self.snapshot, self.target, test_only=True)
        self.target["service_id"] = second["binding_key"]
        self.assertEqual(resolve_binding(self.snapshot, self.target, test_only=True), second)

    def test_discovery_alone_only_supports_tests(self):
        target = {"client_id": "codex", "model_id": "gpt-6.1-sol"}
        snapshot = sample_bindings(**target)
        self.assertEqual(resolve_binding(snapshot, target, test_only=True)["binding_key"],
                         "codex/gpt-6.1-sol")
        with self.assertRaisesRegex(ContractValidationError, "RESOURCE_NOT_READY"):
            resolve_binding(snapshot, target, test_only=False)

    def test_real_requires_all_levels(self):
        for overrides in ({"execution": {"auto_executable": False}},
                          {"execution": {"verified": False}}, {"auth": {"state": "UNKNOWN"}},
                          {"quota": {"remaining": 0}}):
            with self.subTest(overrides=overrides), self.assertRaises(ContractValidationError):
                resolve_binding(sample_bindings(**overrides), self.target, test_only=False)

    def test_malformed_or_unknown_discovery_fails_closed(self):
        for level in (None, {}, {"ok": True, "state": "UNKNOWN"}, {"ok": "true", "state": "YES"}):
            self.snapshot["bindings"][0]["levels"]["discoverable"] = level
            with self.assertRaises(ContractValidationError):
                resolve_binding(self.snapshot, self.target, test_only=True)

    def test_carbon_via_family_alias(self):
        snapshot = sample_bindings(model_family="Carbon")
        for test_only in (True, False):
            with self.assertRaisesRegex(ContractValidationError, "CARBON_AUTO_ROUTE_FORBIDDEN"):
                resolve_binding(snapshot, self.target, test_only=test_only)

    def test_preview_truthiness_is_insufficient_for_dispatch(self):
        for overrides in (
            {"execution": {"scope": "NOT_RUN"}}, {"auth": {"state": "NOT_REQUIRED"}},
            {"availability": "UNKNOWN"}, {"execution": {"verified": "false"}},
            {"execution": {"auto_executable": "false"}}, {"execution": {"evidence": []}},
            {"quota": {"remaining": True}}, {"quota": {"remaining": float("nan")}},
            {"quota": {"expires_at": "invalid"}}, {"quota": {"source": "UNRECOGNIZED"}},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ContractValidationError):
                resolve_binding(sample_bindings(**overrides), self.target, test_only=False)

    def test_invalid_budget_fails_real_dispatch(self):
        for value in (-1, True, float("inf"), float("nan")):
            policy = fixtures._verified_quota_policy()
            policy["budgets"]["doubao"]["execute"] = value
            snapshot = rb.build_bindings(
                catalog=[fixtures._verified_service()], registry=fixtures._registry_matrix(),
                clients=fixtures._verified_clients(), quota_policy=policy, now=fixtures.NOW,
            )
            with self.subTest(value=value), self.assertRaises(ContractValidationError):
                resolve_binding(snapshot, self.target, test_only=False)
