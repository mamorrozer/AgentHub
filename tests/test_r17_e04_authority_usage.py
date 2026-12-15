"""R17-E04: server-side Authority Snapshot and honest usage accounting.

All execution is synthetic: no provider is contacted and no real authorization
is created.  Trust roots / owner leases are provisioned into disposable test
data roots using the same sealed local keys the product uses.
"""
from __future__ import annotations

import copy
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from agenthub_orchestration import (
    AuthoritySnapshotError,
    HostAttempt,
    SharedControlPlane,
    TaskCenterCollectionAdapter,
    WorkerExecutor,
    build_authority_snapshot,
    build_usage_accounting,
    issue_execution_attestation,
    make_result_contract,
    process_launch_count,
    provider_request_count,
    verify_authority_snapshot,
    verify_execution_attestation,
)
from agenthub_orchestration import authority as authority_mod
from agenthub_orchestration.contracts import ContractValidationError
from agenthub_orchestration.evidence import ExecutionEvidenceError
from agenthub_workers import host_trust, owner_lease, trust_policy
from tests.test_r17_orchestration_core import _sample_task
from tests.test_r17_b01_resources import sample_bindings

MODEL = "claude-sonnet-5-5-medium"
PROVIDER = "antigravity-cli"


def _now() -> datetime:
    return datetime.now(timezone.utc)


class TrustSandbox:
    """Disposable signed trust + owner-lease + quota environment."""

    def __init__(self, *, provision: bool = True,
                 providers=(PROVIDER, "codex")):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.workspace = self.root / "Projects"
        self.workspace.mkdir()
        self.data_root = self.root / "data"
        self.data_root.mkdir()
        self.providers = list(providers)
        self._provision = provision
        self._stack = []

    def __enter__(self):
        env = {
            "AGENTHUB_DATA_ROOT_MODE": "test",
            "AGENTHUB_TEST_DATA_ROOT": str(self.data_root),
            "AGENTHUB_DATA_DIR": "",
        }
        self._stack = [
            patch.dict(os.environ, env),
            patch("agenthub_data_root.resolve", return_value=self.data_root),
            patch("agenthub_workers.host_trust._resolve_data_root",
                  return_value=self.data_root),
        ]
        for item in self._stack:
            item.start()
        if self._provision:
            backend = "windows-job" if os.name == "nt" else "posix-process-group"
            host_trust.provision_local_owner_trust(
                data_root=self.data_root, backend=backend,
                allowed_providers=self.providers,
                acknowledgement=host_trust.expected_acknowledgement(backend))
        return self

    def __exit__(self, exc_type, exc, tb):
        for item in reversed(self._stack):
            item.stop()
        self.tmp.cleanup()
        return False

    def project(self, name: str) -> Path:
        path = self.workspace / name
        path.mkdir()
        return path

    def trust_root(self, root_dir: Path, *, models=(MODEL, "gpt-6.1-sol"),
                   limit: int = 10):
        return trust_policy.add_trust_root(
            root_dir, providers=self.providers, auto_allow_models=list(models),
            daily_auto_limit=limit, data_root=self.data_root)

    def lease(self, project: Path, *, hours: int = 8):
        return owner_lease.grant_lease(
            project, providers=self.providers, hours=hours,
            data_root=self.data_root)


def _decision(source: str) -> dict:
    if source == "owner_lease":
        return {"authorized": True, "auth_source": "owner_lease",
                "reason_code": "OK", "policy_ok": True, "worker_ok": True,
                "prereq_ok": True}
    return {"authorized": True, "auth_source": "trust_root", "reason_code": "OK"}


def _build(project: Path, *, provider=PROVIDER, model=MODEL,
           service=f"{PROVIDER}/{MODEL}", attempt="att-e04",
           decision=None, **kwargs):
    return build_authority_snapshot(
        project, provider=provider, model_id=model, service_id=service,
        decision=decision if decision is not None else _decision("trust_root"),
        operation_kind="coding", attempt_id=attempt, **kwargs)


def _verify(snapshot, project: Path, *, provider=PROVIDER, model=MODEL,
            service=f"{PROVIDER}/{MODEL}", attempt="att-e04", **kwargs):
    return verify_authority_snapshot(
        snapshot, project=project, provider=provider, model_id=model,
        service_id=service, operation_kind="coding", attempt_id=attempt,
        **kwargs)


class AuthoritySnapshotTrustRootTests(unittest.TestCase):
    def test_trust_root_snapshot_binds_full_request(self):
        with TrustSandbox() as box:
            project = box.project("alpha")
            box.trust_root(box.workspace)
            snapshot = _build(project, attempt="att-001")
            self.assertEqual(snapshot["permission_state"], "VERIFIED")
            self.assertEqual(snapshot["auth_source"], "trust_root")
            self.assertTrue(snapshot["approval_epoch"].startswith("ahae1."))
            self.assertNotIn("mcp-epoch-", snapshot["approval_epoch"])
            self.assertEqual(snapshot["grant"]["grant_id"][:5], "troot")
            self.assertEqual(snapshot["model_id"], MODEL)
            self.assertEqual(snapshot["service_id"], f"{PROVIDER}/{MODEL}")
            verified = _verify(snapshot, project, attempt="att-001")
            self.assertEqual(verified["digest"], snapshot["digest"])
            epoch = authority_mod.parse_approval_epoch(snapshot["approval_epoch"])
            self.assertEqual(epoch["grant_id"], snapshot["grant"]["grant_id"])
            self.assertEqual(epoch["attempt"], "att-001")
            self.assertEqual(epoch["host_instance_id"],
                             snapshot["host"]["host_instance_id"])

    def test_snapshot_digest_tamper_is_rejected(self):
        with TrustSandbox() as box:
            project = box.project("alpha")
            box.trust_root(box.workspace)
            snapshot = _build(project)
            forged = copy.deepcopy(snapshot)
            forged["model_id"] = "gpt-6.1-sol"
            with self.assertRaises(AuthoritySnapshotError) as caught:
                _verify(forged, project)
            self.assertEqual(caught.exception.reason_code, "AUTHORITY_SNAPSHOT_INVALID")

    def test_epoch_is_bound_to_project_model_channel_and_attempt(self):
        with TrustSandbox() as box:
            first = box.project("alpha")
            second = box.project("beta")
            box.trust_root(box.workspace)
            snapshot = _build(first, attempt="att-A")
            with self.assertRaises(AuthoritySnapshotError) as caught:
                _verify(snapshot, second, attempt="att-A")
            self.assertEqual(caught.exception.reason_code, "AUTHORITY_SNAPSHOT_MISMATCH")

            # A well-formed epoch from another binding cannot be re-sealed into
            # this snapshot and accepted: the epoch payload carries the binding.
            epoch = snapshot["approval_epoch"]
            resealed = copy.deepcopy(snapshot)
            resealed["model_id"] = "gpt-6.1-sol"
            resealed = authority_mod._seal({k: v for k, v in resealed.items()
                                            if k != "digest"})
            self.assertEqual(resealed["approval_epoch"], epoch)
            with self.assertRaises(AuthoritySnapshotError) as caught:
                _verify(resealed, first, model="gpt-6.1-sol")
            self.assertEqual(caught.exception.reason_code, "AUTHORITY_SNAPSHOT_MISMATCH")

            with self.assertRaises(AuthoritySnapshotError) as caught:
                _verify(snapshot, first, service="codex/gpt-6.1-sol")
            self.assertEqual(caught.exception.reason_code, "AUTHORITY_SNAPSHOT_MISMATCH")

            with self.assertRaises(AuthoritySnapshotError) as caught:
                _verify(snapshot, first, attempt="att-B")
            self.assertEqual(caught.exception.reason_code, "AUTHORITY_SNAPSHOT_MISMATCH")

    def test_forged_decision_and_random_epoch_cannot_pass(self):
        with TrustSandbox() as box:
            outside = box.root / "Outside"
            outside.mkdir()
            snapshot = _build(outside)
            self.assertEqual(snapshot["permission_state"], "DENIED")
            self.assertIsNone(snapshot["approval_epoch"])
            self.assertEqual(snapshot["blocker"]["code"], "OUTSIDE_TRUST_ROOT")

            project = box.project("alpha")
            box.trust_root(box.workspace)
            good = _build(project)
            forged = copy.deepcopy(good)
            forged["approval_epoch"] = "mcp-epoch-0123456789abcdef"
            forged = authority_mod._seal({k: v for k, v in forged.items()
                                          if k != "digest"})
            with self.assertRaises(AuthoritySnapshotError) as caught:
                _verify(forged, project)
            self.assertEqual(caught.exception.reason_code, "AUTHORITY_SNAPSHOT_INVALID")

            missing = copy.deepcopy(good)
            missing["approval_epoch"] = None
            missing = authority_mod._seal({k: v for k, v in missing.items()
                                           if k != "digest"})
            with self.assertRaises(AuthoritySnapshotError) as caught:
                _verify(missing, project)
            self.assertEqual(caught.exception.reason_code, "APPROVAL_EPOCH_REQUIRED")

    def test_caller_cannot_supply_authority_fields(self):
        from agenthub_workers.agenthub_mcp import call_tool
        for field in ("verified", "approval_epoch", "authority_snapshot", "permission_state"):
            for name in ("ah_dispatch_task", "ah_authorize_check"):
                result = call_tool(name, {field: True})
                self.assertTrue(result["isError"])
                self.assertEqual(result["structuredContent"]["error"]["code"], "INPUT_INVALID")

    def test_epoch_from_another_host_process_is_refused(self):
        with TrustSandbox() as box:
            project = box.project("alpha")
            box.trust_root(box.workspace)
            snapshot = _build(project)
            with patch.object(authority_mod, "_EPOCH_KEY", b"independent-test-process"):
                with self.assertRaises(AuthoritySnapshotError) as caught:
                    _verify(snapshot, project)
                self.assertEqual(caught.exception.reason_code, "AUTHORITY_SNAPSHOT_INVALID")

    def test_expired_snapshot_is_stale(self):
        with TrustSandbox() as box:
            project = box.project("alpha")
            box.trust_root(box.workspace)
            old = _build(project, now=_now() - timedelta(minutes=16))
            with self.assertRaises(AuthoritySnapshotError) as caught:
                _verify(old, project)
            self.assertEqual(caught.exception.reason_code, "AUTHORITY_SNAPSHOT_STALE")

    def test_daily_budget_exhaustion_denies_snapshot(self):
        with TrustSandbox() as box:
            project = box.project("alpha")
            root = box.trust_root(box.workspace, limit=2)
            for index in range(2):
                trust_policy.consume_daily_budget(
                    root["root_id"], 2, project=project, provider=PROVIDER,
                    model=MODEL, tier=trust_policy.TIER_1, operation_kind="coding",
                    debit_id=f"debit-{index}")
            snapshot = _build(project)
            self.assertEqual(snapshot["permission_state"], "DENIED")
            self.assertEqual(snapshot["blocker"]["code"], "DAILY_AUTO_LIMIT_EXHAUSTED")
            self.assertIsNone(snapshot["approval_epoch"])

    def test_missing_host_trust_denies_without_guessing(self):
        with TrustSandbox(provision=False) as box:
            project = box.project("alpha")
            snapshot = _build(project)
            self.assertEqual(snapshot["permission_state"], "DENIED")
            self.assertEqual(snapshot["identity_state"], "DENIED")
            self.assertFalse(snapshot["trusted"])
            self.assertIsNone(snapshot["approval_epoch"])

    def test_concurrent_snapshots_are_distinct_and_verifiable(self):
        with TrustSandbox() as box:
            project = box.project("alpha")
            box.trust_root(box.workspace)

            def one(index: int):
                return _build(project, attempt=f"att-{index:03d}")

            with ThreadPoolExecutor(max_workers=8) as pool:
                snapshots = list(pool.map(one, range(8)))
            epochs = [item["approval_epoch"] for item in snapshots]
            self.assertEqual(len(set(epochs)), 8)
            for index, snapshot in enumerate(snapshots):
                _verify(snapshot, project, attempt=f"att-{index:03d}")

    def test_snapshot_rechecks_trust_root_after_revocation(self):
        with TrustSandbox() as box:
            project = box.project("alpha")
            box.trust_root(box.workspace)
            snapshot = _build(project)
            self.assertEqual(snapshot["permission_state"], "VERIFIED")
            trust_policy.remove_trust_root(box.workspace, data_root=box.data_root)
            with self.assertRaises(AuthoritySnapshotError) as caught:
                _verify(snapshot, project)
            self.assertEqual(caught.exception.reason_code, "AUTHORITY_SNAPSHOT_STALE")

    def test_snapshot_rechecks_quota_after_budget_is_spent(self):
        with TrustSandbox() as box:
            project = box.project("alpha")
            root = box.trust_root(box.workspace, limit=2)
            snapshot = _build(project)
            self.assertEqual(snapshot["permission_state"], "VERIFIED")
            for index in range(2):
                trust_policy.consume_daily_budget(
                    root["root_id"], 2, project=project, provider=PROVIDER,
                    model=MODEL, tier=trust_policy.TIER_1, operation_kind="coding",
                    debit_id=f"spend-{index}")
            with self.assertRaises(AuthoritySnapshotError) as caught:
                _verify(snapshot, project)
            self.assertEqual(caught.exception.reason_code, "AUTHORITY_SNAPSHOT_STALE")


class AuthoritySnapshotOwnerLeaseTests(unittest.TestCase):
    def test_owner_lease_snapshot_uses_signed_lease_and_quota(self):
        from personal import quota
        with TrustSandbox() as box:
            project = box.project("alpha")
            lease = box.lease(project)
            quota.grant(str(project), "codex", "execute", 3)
            snapshot = _build(project, provider="codex", model="gpt-6.1-sol",
                              service="codex/gpt-6.1-sol",
                              decision=_decision("owner_lease"))
            self.assertEqual(snapshot["permission_state"], "VERIFIED")
            self.assertEqual(snapshot["auth_source"], "owner_lease")
            self.assertEqual(snapshot["grant"]["grant_id"], lease["lease_id"])
            self.assertEqual(snapshot["quota_state"], "VERIFIED")
            self.assertEqual(snapshot["launch_budget"]["remaining"], 3)
            self.assertEqual(
                authority_mod.parse_approval_epoch(snapshot["approval_epoch"])["grant_id"],
                lease["lease_id"])
            _verify(snapshot, project, provider="codex", model="gpt-6.1-sol",
                    service="codex/gpt-6.1-sol")

    def test_revoked_lease_invalidates_verification(self):
        from personal import quota
        with TrustSandbox() as box:
            project = box.project("alpha")
            lease = box.lease(project)
            quota.grant(str(project), "codex", "execute", 2)
            snapshot = _build(project, provider="codex", model="gpt-6.1-sol",
                              service="codex/gpt-6.1-sol",
                              decision=_decision("owner_lease"))
            owner_lease.revoke_lease(lease_id=lease["lease_id"],
                                     data_root=box.data_root)
            with self.assertRaises(AuthoritySnapshotError) as caught:
                _verify(snapshot, project, provider="codex", model="gpt-6.1-sol",
                        service="codex/gpt-6.1-sol")
            self.assertEqual(caught.exception.reason_code, "AUTHORITY_SNAPSHOT_STALE")

    def test_unknown_launch_budget_is_unknown_not_one(self):
        with TrustSandbox() as box:
            project = box.project("alpha")
            box.lease(project)
            snapshot = _build(project, provider="codex", model="gpt-6.1-sol",
                              service="codex/gpt-6.1-sol",
                              decision=_decision("owner_lease"))
            self.assertEqual(snapshot["quota_state"], "UNKNOWN")
            self.assertNotEqual(snapshot["quota_state"], "VERIFIED")
            self.assertEqual(snapshot["permission_state"], "UNKNOWN")
            self.assertIsNone(snapshot["approval_epoch"])
            self.assertEqual(snapshot["blocker"]["code"], "QUOTA_UNKNOWN")
            self.assertIsNone(snapshot["launch_budget"]["remaining"])

    def test_lease_for_another_project_is_not_reused(self):
        from personal import quota
        with TrustSandbox() as box:
            alpha = box.project("alpha")
            beta = box.project("beta")
            box.lease(alpha)
            quota.grant(str(beta), "codex", "execute", 3)
            snapshot = _build(beta, provider="codex", model="gpt-6.1-sol",
                              service="codex/gpt-6.1-sol",
                              decision=_decision("owner_lease"))
            self.assertEqual(snapshot["permission_state"], "DENIED")
            self.assertIsNone(snapshot["approval_epoch"])


class UsageAccountingTests(unittest.TestCase):
    def test_missing_receipt_is_unknown_everywhere(self):
        accounting = build_usage_accounting(receipt=None)
        counters = accounting["counters"]
        for name in ("process_launches", "provider_requests", "total_tokens",
                     "cost_usd", "daily_executions"):
            self.assertEqual(counters[name]["state"], "UNKNOWN")
            self.assertIsNone(counters[name]["value"])
        self.assertIsNone(provider_request_count(accounting))
        self.assertIsNone(process_launch_count(accounting))

    def test_launch_is_a_process_fact_not_a_provider_request(self):
        accounting = build_usage_accounting(receipt={"launch_started": True})
        self.assertEqual(accounting["counters"]["process_launches"]["value"], 1)
        self.assertEqual(accounting["counters"]["provider_requests"]["state"], "UNKNOWN")
        self.assertIsNone(provider_request_count(accounting))
        self.assertEqual(process_launch_count(accounting), 1)

    def test_unverified_broker_start_is_unknown(self):
        accounting = build_usage_accounting(
            receipt={"launch_started": False, "start_outcome": "STARTED_UNVERIFIED"})
        self.assertEqual(accounting["counters"]["process_launches"]["state"], "UNKNOWN")
        self.assertIsNone(accounting["counters"]["process_launches"]["value"])
        self.assertIsNone(process_launch_count(accounting))

    def test_ambiguous_launch_dominates_boolean(self):
        for outcome in ("UNKNOWN", "STARTED_UNVERIFIED"):
            for launched in (True, False):
                usage = build_usage_accounting(receipt={"launch_started": launched,
                                                        "start_outcome": outcome})
                self.assertIsNone(process_launch_count(usage))
                self.assertIsNone(provider_request_count(usage))

    def test_local_and_upstream_http_observations_are_independent(self):
        accounting = build_usage_accounting(receipt={"http_observation": {
            "local_http_requests": 1, "actual_model_requests": 2}})
        self.assertEqual(accounting["counters"]["local_http_requests"]["value"], 1)
        self.assertEqual(provider_request_count(accounting), 2)

    def test_legacy_ambiguous_start_does_not_refund(self):
        from agenthub_orchestration.dispatch import _daily_refund_decision
        for outcome in ("UNKNOWN", "STARTED_UNVERIFIED"):
            self.assertFalse(_daily_refund_decision(
                dict(status="FAILED", start_outcome=outcome, launch_started=False))[0])

    def test_provider_observation_counts_requests(self):
        accounting = build_usage_accounting(
            receipt={"launch_started": True, "actual_model_requests": 2})
        self.assertEqual(accounting["counters"]["provider_requests"]["value"], 2)
        self.assertEqual(accounting["counters"]["provider_requests"]["state"], "MEASURED")
        self.assertEqual(provider_request_count(accounting), 2)

    def test_zero_tokens_is_not_zero_cost(self):
        accounting = build_usage_accounting(
            receipt={"launch_started": True, "usage": {"total_tokens": 0}})
        self.assertEqual(accounting["counters"]["total_tokens"]["value"], 0)
        self.assertEqual(accounting["counters"]["total_tokens"]["state"], "REPORTED")
        self.assertEqual(accounting["counters"]["cost_usd"]["state"], "UNKNOWN")
        self.assertIsNone(accounting["counters"]["cost_usd"]["value"])

    def test_provider_reported_cost_is_reported(self):
        accounting = build_usage_accounting(
            receipt={"launch_started": True,
                     "provider_billing": {"cost_usd": 0.0042}})
        self.assertEqual(accounting["counters"]["cost_usd"]["state"], "REPORTED")
        self.assertAlmostEqual(accounting["counters"]["cost_usd"]["value"], 0.0042)

    def test_d02_settlement_is_passed_through_verbatim(self):
        settlement = {"schema": "agenthub.l01.settlement/1", "settled": True,
                      "action": "release_not_started", "billing_disposition": "NOT_STARTED",
                      "billable": False, "daily_refund_eligible": True, "reason": "X"}
        accounting = build_usage_accounting(receipt={"launch_started": False},
                                            settlement=settlement)
        self.assertTrue(accounting["settlement"]["authoritative"])
        self.assertEqual(accounting["settlement"]["document"], settlement)
        self.assertNotIn("recomputed_refund", accounting["settlement"])

    def test_daily_executions_is_a_ledger_fact(self):
        accounting = build_usage_accounting(
            receipt={"launch_started": True},
            daily_budget={"date": "2026-12-15", "used": 3, "limit": 10, "remaining": 7})
        self.assertEqual(accounting["counters"]["daily_executions"]["value"], 3)
        self.assertEqual(accounting["counters"]["daily_executions"]["limit"], 10)
        self.assertEqual(accounting["counters"]["daily_executions"]["remaining"], 7)

    def test_test_only_adapter_measures_zero_provider_requests(self):
        accounting = build_usage_accounting(
            receipt={"launch_started": True}, test_only=True)
        self.assertEqual(accounting["counters"]["provider_requests"]["value"], 0)
        self.assertEqual(accounting["counters"]["provider_requests"]["state"], "MEASURED")
        self.assertEqual(provider_request_count(accounting), 0)


class ExecutionEvidenceBindingTests(unittest.TestCase):
    def setUp(self):
        self.box = TrustSandbox().__enter__()
        self.addCleanup(self.box.__exit__, None, None, None)
        self.project = self.box.project("alpha")
        self.identity = dict(task_id="TASK-E04", plan_id="PLAN-E04", step_id="STEP-E04",
                             run_id="RUN-E04", attempt_id="ATT-E04", client_id="codex")
        self.artifacts = [{"path": "out.txt", "sha256": "a" * 64, "bytes": 8}]

    def _issue(self, **kwargs):
        return issue_execution_attestation(
            identity=self.identity, project_root=self.project,
            execution_tier="LOCAL_TRUSTED_OWNER", approval_epoch="ahae1.test",
            result_status="RESULT_READY", artifacts=self.artifacts,
            model_id="gpt-6.1-sol", service_id="codex/gpt-6.1-sol")

    def test_attestation_binds_model_and_channel(self):
        att = self._issue()
        self.assertEqual(att["schema"], "agenthub.execution-evidence/2")
        self.assertEqual(att["model_id"], "gpt-6.1-sol")
        self.assertEqual(att["service_id"], "codex/gpt-6.1-sol")
        verified = verify_execution_attestation(
            att, identity=self.identity, project_root=self.project,
            approval_epoch="ahae1.test", execution_tier="LOCAL_TRUSTED_OWNER",
            result_status="RESULT_READY", artifacts=self.artifacts,
            model_id="gpt-6.1-sol", service_id="codex/gpt-6.1-sol")
        self.assertEqual(verified["schema"], "agenthub.execution-evidence/2")

        with self.assertRaises(ExecutionEvidenceError) as caught:
            verify_execution_attestation(
                att, identity=self.identity, project_root=self.project,
                approval_epoch="ahae1.test", execution_tier="LOCAL_TRUSTED_OWNER",
                result_status="RESULT_READY", artifacts=self.artifacts,
                model_id="claude-sonnet-5-5-medium", service_id="codex/gpt-6.1-sol")
        self.assertEqual(caught.exception.reason_code, "EVIDENCE_MODEL_MISMATCH")

        with self.assertRaises(ExecutionEvidenceError) as caught:
            verify_execution_attestation(
                att, identity=self.identity, project_root=self.project,
                approval_epoch="ahae1.test", execution_tier="LOCAL_TRUSTED_OWNER",
                result_status="RESULT_READY", artifacts=self.artifacts,
                model_id="gpt-6.1-sol", service_id="antigravity-cli/other")
        self.assertEqual(caught.exception.reason_code, "EVIDENCE_CHANNEL_MISMATCH")

    def test_attestation_rejects_cross_project_expiry_and_tampering(self):
        att = self._issue()
        other = self.box.project("beta")
        with self.assertRaises(ExecutionEvidenceError) as caught:
            verify_execution_attestation(
                att, identity=self.identity, project_root=other,
                approval_epoch="ahae1.test", execution_tier="LOCAL_TRUSTED_OWNER",
                result_status="RESULT_READY", artifacts=self.artifacts,
                model_id="gpt-6.1-sol", service_id="codex/gpt-6.1-sol")
        self.assertEqual(caught.exception.reason_code, "EVIDENCE_PROJECT_MISMATCH")

        with self.assertRaises(ExecutionEvidenceError) as caught:
            verify_execution_attestation(
                att, identity=self.identity, project_root=self.project,
                approval_epoch="ahae1.test", execution_tier="LOCAL_TRUSTED_OWNER",
                result_status="RESULT_READY", artifacts=self.artifacts,
                model_id="gpt-6.1-sol", service_id="codex/gpt-6.1-sol",
                now=_now() + timedelta(hours=25))
        self.assertEqual(caught.exception.reason_code, "EVIDENCE_EXPIRED")

        tampered = dict(att, result_status="FAILED")
        with self.assertRaises(ExecutionEvidenceError):
            verify_execution_attestation(
                tampered, identity=self.identity, project_root=self.project,
                approval_epoch="ahae1.test", execution_tier="LOCAL_TRUSTED_OWNER",
                result_status="FAILED", artifacts=self.artifacts,
                model_id="gpt-6.1-sol", service_id="codex/gpt-6.1-sol")

    def test_contract_rejects_model_or_service_downgrade(self):
        att = self._issue()
        base = dict(layer="LIGHTWEIGHT_INVOKE", operation="start", status="RESULT_READY",
                    reason_code="OK", identity=self.identity, adapter_id="test",
                    evidence=self.artifacts, test_only=False, attestation=att)
        with self.assertRaises(ContractValidationError):
            make_result_contract(**dict(base, model_id="claude-sonnet-5-5-medium"))
        with self.assertRaises(ContractValidationError):
            make_result_contract(**dict(base, model_id="gpt-6.1-sol",
                                        service_id="antigravity-cli/other"))
        ok = make_result_contract(**dict(base, model_id="gpt-6.1-sol",
                                         service_id="codex/gpt-6.1-sol"))
        self.assertTrue(ok["verification"]["execution_verified"])
        other = self.box.project("beta")
        with self.assertRaises(ContractValidationError):
            make_result_contract(**dict(base, model_id="gpt-6.1-sol",
                                        service_id="codex/gpt-6.1-sol",
                                        project_root=str(other)))
        with self.assertRaises(ContractValidationError):
            make_result_contract(**dict(base, model_id="gpt-6.1-sol",
                                        service_id="codex/gpt-6.1-sol",
                                        project_root=str(self.project),
                                        approval_epoch="ahae1.other"))
        with self.assertRaises(ContractValidationError):
            make_result_contract(**dict(base, model_id="gpt-6.1-sol",
                                        service_id="codex/gpt-6.1-sol",
                                        evidence=[]))


class RuntimeSnapshotGateTests(unittest.TestCase):
    def setUp(self):
        task = _sample_task(operation="start")
        task["payload"]["expected_artifacts"] = ["out.txt"]
        task["authority"]["execution_tier"] = "LOCAL_TRUSTED_OWNER"
        task["authority"]["approval_epoch"] = "epoch-e04"
        self.task = task
        self.grant = HostAttempt(task, "codex/gpt-6.1-sol", "epoch-e04")
        self.plane = SharedControlPlane(
            task_center=TaskCenterCollectionAdapter(
                {"tasks": [{"task_id": "TASK-001", "state": "APPROVED"}]}))
        self.box = TrustSandbox().__enter__()
        self.addCleanup(self.box.__exit__, None, None, None)
        self.project = self.box.project("alpha")
        self.box.trust_root(self.box.workspace)
        self.runtime = WorkerExecutor(
            self.project, lookup=lambda _: self.grant,
            bindings=lambda: sample_bindings("codex", "gpt-6.1-sol"),
            control_plane=self.plane)

    def _run(self):
        with patch.object(self.runtime.router, "evaluate",
                          return_value={"status": "PREPARED"}):
            return self.runtime.execute("TASK-001", caller_id="leader-main",
                                        layer="LIGHTWEIGHT_INVOKE")

    def test_owner_tier_without_snapshot_is_blocked(self):
        result = self._run()
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["reason_code"], "AUTHORITY_SNAPSHOT_REQUIRED")

    def test_stale_or_foreign_snapshot_is_blocked(self):
        stale = build_authority_snapshot(
            self.project, provider="codex", model_id="gpt-6.1-sol",
            service_id="codex/gpt-6.1-sol", decision=_decision("trust_root"),
            operation_kind="coding", attempt_id="ATT-001",
            now=_now() - timedelta(minutes=30))
        self.task["authority"]["approval_epoch"] = stale["approval_epoch"]
        self.grant = HostAttempt(self.task, "codex/gpt-6.1-sol",
                                 stale["approval_epoch"],
                                 authority_snapshot=stale)
        result = self._run()
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["reason_code"], "AUTHORITY_SNAPSHOT_STALE")

        other = self.box.project("beta")
        foreign = build_authority_snapshot(
            other, provider="codex", model_id="gpt-6.1-sol",
            service_id="codex/gpt-6.1-sol", decision=_decision("trust_root"),
            operation_kind="coding", attempt_id="ATT-001")
        self.task["authority"]["approval_epoch"] = foreign["approval_epoch"]
        self.grant = HostAttempt(self.task, "codex/gpt-6.1-sol",
                                 foreign["approval_epoch"],
                                 authority_snapshot=foreign)
        result = self._run()
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["reason_code"], "AUTHORITY_SNAPSHOT_MISMATCH")


class McpInvocationAuthorityTests(unittest.TestCase):
    def test_fabricated_authorization_never_yields_an_epoch(self):
        with TrustSandbox(provision=False) as box:
            project = box.project("alpha")
            from agenthub_orchestration.mcp_runtime import Invocation
            invocation = Invocation(project, "codex", "gpt-6.1-sol",
                                    {"authorized": False, "reason_code": "PERMISSION_DENIED"})
            decision = invocation.prepare()
            self.assertEqual(decision["status"], "BLOCKED")
            snapshot = (decision.get("data") or {}).get("authority")
            self.assertIsNotNone(snapshot)
            self.assertIsNone(snapshot["approval_epoch"])
            self.assertNotEqual(snapshot.get("auth_source"), "trust_root")

    def test_trust_root_invocation_mints_attempt_bound_epoch(self):
        with TrustSandbox() as box:
            project = box.project("alpha")
            box.trust_root(box.workspace)
            from agenthub_orchestration import mcp_runtime

            invocation = mcp_runtime.Invocation(
                project, PROVIDER, MODEL, _decision("trust_root"))
            service = f"{PROVIDER}/{MODEL}"
            with patch.object(mcp_runtime, "resolve_execution_resource",
                              return_value={"binding_key": service, "execution_class": "AGENT_RUNTIME"}):
                prepared = invocation.prepare()
            self.assertEqual(prepared["status"], "PREPARED", prepared)
            snapshot = invocation.snapshot
            self.assertTrue(snapshot["approval_epoch"].startswith("ahae1."))
            self.assertEqual(invocation.task["authority"]["approval_epoch"],
                             snapshot["approval_epoch"])
            verify_authority_snapshot(
                snapshot, project=project, provider=PROVIDER, model_id=MODEL,
                service_id=service, operation_kind="coding",
                attempt_id=invocation.task["identity"]["attempt_id"])

            second = mcp_runtime.Invocation(project, PROVIDER, MODEL,
                                            _decision("trust_root"))
            with patch.object(mcp_runtime, "resolve_execution_resource",
                              return_value={"binding_key": service, "execution_class": "AGENT_RUNTIME"}):
                second.prepare()
            self.assertNotEqual(snapshot["approval_epoch"],
                                second.snapshot["approval_epoch"])
            self.assertFalse(snapshot["approval_epoch"].startswith("mcp-epoch-"))


if __name__ == "__main__":
    unittest.main()