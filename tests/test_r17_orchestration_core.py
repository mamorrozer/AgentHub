"""Targeted regression suite for R17-A01 Two-Layer Orchestration Core.

Covers:
- valid Task & Result contracts (LIGHTWEIGHT_INVOKE & FULL_GOVERNANCE)
- missing required fields, unsupported schema/version, unknown top-level fields
- invalid operations, invalid statuses, invalid lifecycle transitions
- unknown usage honesty (never fill 0) & measured usage evidence requirement
- fail-closed authority (missing/unknown/denied permission, identity, model, quota, epoch)
- Carbon explicit-human-only guard (no auto-route, fallback, or escalation)
- recursive sensitive-field redaction (keys & inline tokens)
- UNCERTAIN anti-replay (contract + lifecycle + TaskCenterPort)
- anti-recursion (Worker cannot create Leader tasks or enable sub-planning)
- honest verification claims (no unverified execution_verified/auto_executable/production_eligible)
- unidirectional worker-result/1 compatibility adapters
- Shared Control Plane vertical slice (ExtRegistry, ModelCatalog, TaskCenter, Broker)
"""

from __future__ import annotations

import copy
import unittest

from agenthub_ext import registry as ext_registry
from agenthub_model_router import catalog as model_catalog
from agenthub_orchestration import (
    CONTRACT_VERSION,
    ContractValidationError,
    ExtRegistryAdapter,
    ModelRouterCatalogAdapter,
    OrchestrationRouter,
    RESULT_CONTRACT_SCHEMA,
    SharedControlPlane,
    TASK_CONTRACT_SCHEMA,
    TaskCenterCollectionAdapter,
    can_replay,
    from_worker_result_v1,
    make_result_contract,
    task_contract_to_worker_task,
    to_worker_result_v1,
    unknown_usage,
    unverified_claim,
    validate_result_contract,
    validate_task_contract,
    validate_transition,
)
from agenthub_workers.contract import RESULT_FIELDS, SCHEMA as WORKER_V1_SCHEMA, make_envelope


def _sample_identity(client_id: str = "codex") -> dict:
    return {
        "leader_task_id": "TASK-001",
        "plan_id": "PLAN-001",
        "step_id": "STEP-001",
        "run_id": "RUN-001",
        "attempt_id": "ATT-001",
        "task_id": "TASK-001",
        "client_id": client_id,
    }


def _sample_task(
    *,
    layer: str = "LIGHTWEIGHT_INVOKE",
    operation: str = "prepare",
    client_id: str = "codex",
    model_id: str | None = "gpt-6.1-sol",
    approval_epoch: str | None = None,
) -> dict:
    return {
        "schema": TASK_CONTRACT_SCHEMA,
        "version": CONTRACT_VERSION,
        "layer": layer,
        "operation": operation,
        "identity": _sample_identity(client_id=client_id),
        "caller": {
            "role": "LEADER",
            "caller_id": "leader-main",
            "planning_depth": 0,
            "allow_sub_planning": True,
            "creates_leader_task": False,
        },
        "authority": {
            "permission_state": "VERIFIED",
            "identity_state": "VERIFIED",
            "quota_state": "VERIFIED",
            "execution_tier": "TEST_ONLY",
            "approval_epoch": approval_epoch,
        },
        "target": {
            "client_id": client_id,
            "service_id": None,
            "model_id": model_id,
            "selection_mode": "AUTO",
            "explicit_human_selection": False,
            "is_fallback": False,
            "is_escalation": False,
        },
        "payload": {
            "prompt": "Run bounded unit check",
            "inputs": [],
            "expected_artifacts": ["result.json"],
        },
        "budget": {"max_launches": 1},
        "timeout_seconds": 30,
    }


# Exercise redaction with generated dummy data.
SYNTHETIC_API_KEY = "sk-" + "dummy" * 5

class FakeBroker:
    is_host_broker = True
    test_only = True

    def __init__(self, status: str = "SUPPORTED_TEST_ONLY"):
        self._status = status

    def doctor(self) -> dict:
        return {"status": self._status, "test_only": True, "detail": "synthetic broker"}

    def prepare(self, request: dict) -> dict:
        return {"state": "PREPARED", "prepared_id": "prep-1", "host_authorized": True}

    def start(self, prepared: dict) -> dict:
        return {"state": "STARTED", "started": True, "launch_id": "launch-1"}

    def poll(self, handle: dict) -> dict:
        return {"state": "RUNNING"}

    def cancel(self, handle: dict) -> dict:
        return {"state": "CANCELLED"}

    def reconcile(self, handle: dict) -> dict:
        return {"state": "UNKNOWN"}

    def cleanup(self, handle: dict) -> dict:
        return {"state": "CLEANED"}


class TestTaskAndResultContracts(unittest.TestCase):
    def test_valid_lightweight_and_governance_tasks(self):
        lw = validate_task_contract(_sample_task(layer="LIGHTWEIGHT_INVOKE"))
        self.assertEqual(lw["schema"], TASK_CONTRACT_SCHEMA)
        self.assertEqual(lw["version"], CONTRACT_VERSION)
        self.assertEqual(lw["layer"], "LIGHTWEIGHT_INVOKE")

        gov = validate_task_contract(
            _sample_task(layer="FULL_GOVERNANCE", approval_epoch="epoch-2026-12-15")
        )
        self.assertEqual(gov["layer"], "FULL_GOVERNANCE")
        self.assertEqual(gov["authority"]["approval_epoch"], "epoch-2026-12-15")

    def test_missing_required_field_rejected(self):
        task = _sample_task()
        del task["authority"]
        with self.assertRaises(ContractValidationError) as ctx:
            validate_task_contract(task)
        self.assertEqual(ctx.exception.reason_code, "MISSING_REQUIRED_FIELD")

    def test_unsupported_schema_or_version_rejected(self):
        task = _sample_task()
        task["version"] = "2.0.0"
        with self.assertRaises(ContractValidationError) as ctx:
            validate_task_contract(task)
        self.assertEqual(ctx.exception.reason_code, "SCHEMA_VERSION_UNSUPPORTED")

    def test_unknown_top_level_field_rejected_but_ext_allowed(self):
        task = _sample_task()
        task["unexpected_flag"] = True
        with self.assertRaises(ContractValidationError) as ctx:
            validate_task_contract(task)
        self.assertEqual(ctx.exception.reason_code, "UNKNOWN_FIELD_REJECTED")

        valid_ext = _sample_task()
        valid_ext["ext"] = {"trace_tag": "r17-a01"}
        out = validate_task_contract(valid_ext)
        self.assertEqual(out["ext"]["trace_tag"], "r17-a01")

    def test_invalid_operation_and_status_rejected(self):
        task = _sample_task(operation="launch_raw_shell")
        with self.assertRaises(ContractValidationError) as ctx:
            validate_task_contract(task)
        self.assertEqual(ctx.exception.reason_code, "INVALID_OPERATION")

        with self.assertRaises(ContractValidationError) as ctx2:
            make_result_contract(
                layer="LIGHTWEIGHT_INVOKE",
                operation="poll",
                status="SUCCESS",
                reason_code="OK",
                identity=_sample_identity(),
                adapter_id="test-adapter",
            )
        self.assertEqual(ctx2.exception.reason_code, "INVALID_STATUS")

    def test_fail_closed_authority_and_model_unknown(self):
        # Permission UNKNOWN
        t1 = _sample_task()
        t1["authority"]["permission_state"] = "UNKNOWN"
        with self.assertRaises(ContractValidationError) as c1:
            validate_task_contract(t1)
        self.assertEqual(c1.exception.reason_code, "PERMISSION_UNKNOWN")

        # Permission DENIED
        t2 = _sample_task()
        t2["authority"]["permission_state"] = "DENIED"
        with self.assertRaises(ContractValidationError) as c2:
            validate_task_contract(t2)
        self.assertEqual(c2.exception.reason_code, "PERMISSION_DENIED")

        # Identity UNKNOWN
        t3 = _sample_task()
        t3["authority"]["identity_state"] = "UNKNOWN"
        with self.assertRaises(ContractValidationError) as c3:
            validate_task_contract(t3)
        self.assertEqual(c3.exception.reason_code, "IDENTITY_UNKNOWN")

        # Quota UNKNOWN for non-local
        t4 = _sample_task()
        t4["authority"]["quota_state"] = "UNKNOWN"
        with self.assertRaises(ContractValidationError) as c4:
            validate_task_contract(t4)
        self.assertEqual(c4.exception.reason_code, "QUOTA_UNKNOWN")

        # Model UNKNOWN for non-local
        t5 = _sample_task(model_id=None)
        with self.assertRaises(ContractValidationError) as c5:
            validate_task_contract(t5)
        self.assertEqual(c5.exception.reason_code, "MODEL_UNKNOWN")

        # FULL_GOVERNANCE missing approval_epoch
        t6 = _sample_task(layer="FULL_GOVERNANCE", approval_epoch=None)
        with self.assertRaises(ContractValidationError) as c6:
            validate_task_contract(t6)
        self.assertEqual(c6.exception.reason_code, "APPROVAL_EPOCH_REQUIRED")

        # Local deterministic path does not require model_id or quota_state=VERIFIED
        t_local = _sample_task(client_id="local", model_id=None)
        t_local["authority"]["quota_state"] = "UNKNOWN"
        validated_local = validate_task_contract(t_local)
        self.assertEqual(validated_local["target"]["client_id"], "local")

    def test_carbon_guard_explicit_human_only(self):
        # AUTO rejected
        t_auto = _sample_task(model_id="gemini-4-carbon-medium")
        with self.assertRaises(ContractValidationError) as c1:
            validate_task_contract(t_auto)
        self.assertEqual(c1.exception.reason_code, "CARBON_AUTO_ROUTE_FORBIDDEN")

        # Fallback rejected even if EXPLICIT
        t_fb = _sample_task(model_id="gemini-4-carbon-medium")
        t_fb["target"].update({
            "selection_mode": "EXPLICIT",
            "explicit_human_selection": True,
            "is_fallback": True,
        })
        with self.assertRaises(ContractValidationError) as c2:
            validate_task_contract(t_fb)
        self.assertEqual(c2.exception.reason_code, "CARBON_AUTO_ROUTE_FORBIDDEN")

        # Escalation rejected
        t_esc = _sample_task(model_id="gemini-4-carbon-medium")
        t_esc["target"].update({
            "selection_mode": "EXPLICIT",
            "explicit_human_selection": True,
            "is_escalation": True,
        })
        with self.assertRaises(ContractValidationError) as c3:
            validate_task_contract(t_esc)
        self.assertEqual(c3.exception.reason_code, "CARBON_AUTO_ROUTE_FORBIDDEN")

        # Explicit human selection allowed
        t_ok = _sample_task(model_id="gemini-4-carbon-medium")
        t_ok["target"].update({
            "selection_mode": "EXPLICIT",
            "explicit_human_selection": True,
            "is_fallback": False,
            "is_escalation": False,
        })
        validated = validate_task_contract(t_ok)
        self.assertEqual(validated["target"]["model_id"], "gemini-4-carbon-medium")

    def test_anti_recursion_for_worker_caller(self):
        t_leader = _sample_task()
        t_leader["caller"] = {
            "role": "WORKER",
            "caller_id": "worker-1",
            "planning_depth": 1,
            "allow_sub_planning": False,
            "creates_leader_task": True,
        }
        with self.assertRaises(ContractValidationError) as c1:
            validate_task_contract(t_leader)
        self.assertEqual(c1.exception.reason_code, "WORKER_RECURSION_FORBIDDEN")

        t_sub = _sample_task()
        t_sub["caller"] = {
            "role": "WORKER",
            "caller_id": "worker-1",
            "planning_depth": 1,
            "allow_sub_planning": True,
            "creates_leader_task": False,
        }
        with self.assertRaises(ContractValidationError) as c2:
            validate_task_contract(t_sub)
        self.assertEqual(c2.exception.reason_code, "SUB_PLANNING_FORBIDDEN")

        t_depth0 = _sample_task()
        t_depth0["caller"] = {
            "role": "WORKER",
            "caller_id": "worker-1",
            "planning_depth": 0,
            "allow_sub_planning": False,
            "creates_leader_task": False,
        }
        with self.assertRaises(ContractValidationError) as c3:
            validate_task_contract(t_depth0)
        self.assertEqual(c3.exception.reason_code, "WORKER_RECURSION_FORBIDDEN")

    def test_unknown_usage_forbids_zero_and_measured_requires_evidence(self):
        # Valid UNKNOWN usage
        res = make_result_contract(
            layer="LIGHTWEIGHT_INVOKE",
            operation="poll",
            status="RESULT_READY",
            reason_code="OK",
            identity=_sample_identity(),
            adapter_id="test-adapter",
            usage=unknown_usage(),
        )
        self.assertEqual(res["usage"]["state"], "UNKNOWN")
        self.assertIsNone(res["usage"]["total_tokens"])

        # UNKNOWN with 0 must fail
        bad_usage = unknown_usage()
        bad_usage["total_tokens"] = 0
        with self.assertRaises(ContractValidationError) as c1:
            make_result_contract(
                layer="LIGHTWEIGHT_INVOKE",
                operation="poll",
                status="RESULT_READY",
                reason_code="OK",
                identity=_sample_identity(),
                adapter_id="test-adapter",
                usage=bad_usage,
            )
        self.assertEqual(c1.exception.reason_code, "UNMEASURED_USAGE_ZERO_FORBIDDEN")

        # MEASURED without evidence_ref must fail
        with self.assertRaises(ContractValidationError) as c2:
            make_result_contract(
                layer="LIGHTWEIGHT_INVOKE",
                operation="poll",
                status="RESULT_READY",
                reason_code="OK",
                identity=_sample_identity(),
                adapter_id="test-adapter",
                usage={"state": "MEASURED", "input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            )
        self.assertEqual(c2.exception.reason_code, "INPUT_INVALID")

    def test_uncertain_replay_forbidden_and_honest_verification(self):
        with self.assertRaises(ContractValidationError) as c1:
            make_result_contract(
                layer="FULL_GOVERNANCE",
                operation="poll",
                status="UNCERTAIN",
                reason_code="UNKNOWN_REQUIRES_RECONCILE",
                identity=_sample_identity(),
                adapter_id="test-adapter",
                replay_allowed=True,
            )
        self.assertEqual(c1.exception.reason_code, "UNCERTAIN_REPLAY_FORBIDDEN")

        with self.assertRaises(ContractValidationError) as c2:
            make_result_contract(
                layer="FULL_GOVERNANCE",
                operation="poll",
                status="RESULT_READY",
                reason_code="OK",
                identity=_sample_identity(),
                adapter_id="test-adapter",
                test_only=True,
                verification={
                    "execution_verified": True,
                    "auto_executable": False,
                    "production_eligible": False,
                    "evidence_tier": "SYNTHETIC",
                },
            )
        self.assertEqual(c2.exception.reason_code, "UNVERIFIED_CLAIM_FORBIDDEN")

    def test_sensitive_field_redaction(self):
        task = _sample_task()
        task["payload"]["api_key"] = SYNTHETIC_API_KEY
        task["payload"]["nested"] = {
            "authorization": "Bearer supersecrettoken123456",
            "note": "header Bearer supersecrettoken123456 and " + SYNTHETIC_API_KEY,
        }
        task["ext"] = {"password": "hunter2", "safe": "ok"}
        validated = validate_task_contract(task)
        self.assertNotIn("api_key", validated["payload"])
        self.assertNotIn("authorization", validated["payload"]["nested"])
        self.assertNotIn("supersecrettoken123456", validated["payload"]["nested"]["note"])
        self.assertNotIn(SYNTHETIC_API_KEY, validated["payload"]["nested"]["note"])
        self.assertNotIn("password", validated["ext"])
        self.assertEqual(validated["ext"]["safe"], "ok")

        res = make_result_contract(
            layer="LIGHTWEIGHT_INVOKE",
            operation="poll",
            status="FAILED",
            reason_code="CLIENT_ERROR_EVENT",
            reason_detail="failed with Bearer topsecretvalue99999",
            identity=_sample_identity(),
            adapter_id="test-adapter",
            data={"access_token": "tok-123", "nested": {"secret": "s", "ok": "yes"}},
        )
        self.assertNotIn("topsecretvalue99999", res["reason_detail"])
        self.assertNotIn("access_token", res["data"])
        self.assertNotIn("secret", res["data"]["nested"])
        self.assertEqual(res["data"]["nested"]["ok"], "yes")


class TestLifecycleStateMachine(unittest.TestCase):
    def test_happy_path_and_uncertain_reconcile(self):
        validate_transition("NEW", "PREPARED", operation="prepare")
        validate_transition("PREPARED", "RUNNING", operation="start")
        validate_transition("RUNNING", "UNCERTAIN", operation="poll")
        validate_transition("UNCERTAIN", "FAILED", operation="reconcile")
        validate_transition("FAILED", "CLEANED", operation="cleanup")
        self.assertTrue(can_replay("PREPARED"))
        self.assertFalse(can_replay("UNCERTAIN"))
        self.assertFalse(can_replay("RESULT_READY"))

    def test_uncertain_start_and_running_cleanup_blocked(self):
        with self.assertRaises(ContractValidationError) as c1:
            validate_transition("UNCERTAIN", "RUNNING", operation="start")
        self.assertEqual(c1.exception.reason_code, "UNCERTAIN_REPLAY_FORBIDDEN")

        with self.assertRaises(ContractValidationError) as c2:
            validate_transition("RUNNING", "CLEANED", operation="cleanup")
        self.assertEqual(c2.exception.reason_code, "CLEANUP_REFUSED_NOT_TERMINAL")

        with self.assertRaises(ContractValidationError) as c3:
            validate_transition("CLEANED", "PREPARED", operation="prepare")
        self.assertEqual(c3.exception.reason_code, "INVALID_STATE_TRANSITION")


class TestWorkerResultV1Compat(unittest.TestCase):
    def test_from_and_to_worker_result_v1_preserves_invariants(self):
        v1 = make_envelope(
            "poll",
            "UNCERTAIN",
            "codex-adapter",
            "codex",
            leader_task_id="TASK-001",
            plan_id="PLAN-001",
            step_id="STEP-001",
            run_id="RUN-001",
            attempt_id="ATT-001",
            reason_code="UNKNOWN_REQUIRES_RECONCILE",
            data={"replay_allowed": True},  # deliberately unsafe legacy flag
        )
        mapped = from_worker_result_v1(v1, layer="FULL_GOVERNANCE")
        self.assertEqual(mapped["schema"], RESULT_CONTRACT_SCHEMA)
        self.assertEqual(mapped["status"], "UNCERTAIN")
        self.assertFalse(mapped["replay_allowed"])
        self.assertTrue(mapped["reconcile_required"])
        self.assertEqual(mapped["usage"]["state"], "UNKNOWN")
        self.assertIsNone(mapped["usage"]["total_tokens"])
        self.assertFalse(mapped["verification"]["execution_verified"])
        self.assertFalse(mapped["verification"]["production_eligible"])

        projected = to_worker_result_v1(mapped)
        self.assertEqual(projected["schema"], WORKER_V1_SCHEMA)
        self.assertEqual(tuple(projected.keys()), RESULT_FIELDS)
        self.assertEqual(projected["status"], "UNCERTAIN")
        self.assertFalse(projected["production_eligible"])
        self.assertFalse(projected["data"]["replay_allowed"])

    def test_doctor_readiness_v1_maps_honestly(self):
        v1_doc = make_envelope(
            "doctor",
            "SUPPORTED_TEST_ONLY",
            "codex-adapter",
            "codex",
            reason_code="OK",
        )
        mapped = from_worker_result_v1(v1_doc)
        self.assertEqual(mapped["status"], "NEW")
        self.assertEqual(mapped["data"]["worker_v1_status"], "SUPPORTED_TEST_ONLY")
        self.assertFalse(mapped["verification"]["execution_verified"])

    def test_task_contract_to_worker_task_projection(self):
        worker_task = task_contract_to_worker_task(_sample_task())
        self.assertEqual(worker_task["task_id"], "TASK-001")
        self.assertEqual(worker_task["model"], "gpt-6.1-sol")


class TestSharedControlPlaneVerticalSlice(unittest.TestCase):
    def _build_plane(self, *, task_center_state: str = "APPROVED", broker_status: str = "SUPPORTED_TEST_ONLY"):
        matrix = ext_registry.build(
            discovery={
                "generated_at": "2026-12-15T00:00:00Z",
                "clients": {
                    "codex": {"installed": True, "auth": {"status": "LOGGED_IN"}},
                    "workbuddy": {"installed": True},
                },
            },
            config_doc={
                "projects": {
                    "agenthub": {
                        "codex": {"enabled": True, "subscription_status": "available"},
                    }
                }
            },
        )
        cat = model_catalog.load(
            services=[
                {
                    "channel_id": "codex",
                    "model_id": "gpt-6.1-sol",
                    "client_id": "codex",
                    "auth": {"state": "VERIFIED"},
                    "execution": {"verified": False},
                    "availability": "AVAILABLE",
                },
                {
                    "channel_id": "gemini",
                    "model_id": "gemini-4-neon-medium",
                    "client_id": "gemini",
                    "auth": {"state": "UNVERIFIED"},
                    "execution": {"verified": False},
                    "availability": "UNKNOWN",
                },
            ]
        )
        tc = {"schema": "agenthub.taskcenter.collection/1", "tasks": [{"task_id": "TASK-001", "source": "s1", "state": task_center_state}]}
        return SharedControlPlane(
            agent_registry=ExtRegistryAdapter(matrix),
            model_catalog=ModelRouterCatalogAdapter(cat),
            task_center=TaskCenterCollectionAdapter(tc),
            launch_broker=FakeBroker(status=broker_status),
        )

    def test_admit_test_only_prepare_through_control_plane(self):
        router = OrchestrationRouter(self._build_plane())
        result = router.evaluate(_sample_task(layer="LIGHTWEIGHT_INVOKE", operation="prepare"))
        self.assertEqual(result["status"], "PREPARED")
        self.assertEqual(result["reason_code"], "OK")
        self.assertEqual(result["usage"]["state"], "UNKNOWN")
        self.assertIsNone(result["usage"]["total_tokens"])
        self.assertFalse(result["verification"]["execution_verified"])
        self.assertEqual(result["data"]["model_request"], "NONE")

    def test_manual_required_agent_blocked_honestly(self):
        router = OrchestrationRouter(self._build_plane())
        task = _sample_task(client_id="workbuddy", model_id="workbuddy-default")
        result = router.evaluate(task)
        self.assertEqual(result["status"], "MANUAL_REQUIRED")
        self.assertEqual(result["reason_code"], "MANUAL_ONLY")

    def test_task_center_uncertain_blocks_start_replay(self):
        router = OrchestrationRouter(self._build_plane(task_center_state="UNCERTAIN"))
        task = _sample_task(layer="FULL_GOVERNANCE", operation="start", approval_epoch="epoch-1")
        result = router.evaluate(task)
        self.assertEqual(result["status"], "UNCERTAIN")
        self.assertEqual(result["reason_code"], "UNCERTAIN_REPLAY_FORBIDDEN")
        self.assertFalse(result["replay_allowed"])
        self.assertTrue(result["reconcile_required"])

    def test_invalid_contract_returns_valid_fail_closed_result(self):
        router = OrchestrationRouter(self._build_plane())
        bad_task = _sample_task()
        bad_task["authority"]["permission_state"] = "UNKNOWN"
        result = router.evaluate(bad_task)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["reason_code"], "PERMISSION_UNKNOWN")
        # Ensure the returned error envelope itself passes strict validation.
        validate_result_contract(copy.deepcopy(result))


if __name__ == "__main__":
    unittest.main()
