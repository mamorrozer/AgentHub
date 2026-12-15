"""R17-E02 execution-class resolver boundaries (pure, no process launch)."""
import copy
import unittest

from agenthub_model_router import policy
from agenthub_model_router import resource_binding as rb
from agenthub_orchestration import execution_resources as er
from agenthub_orchestration.contracts import ContractValidationError
from agenthub_workers.adapters.workbuddy_dual_channel import (
    build_workbuddy_dual_channel_registration,
)


def _public_snapshot():
    return rb.build_bindings(**rb.load_inputs(), policy=policy.load())


def _workbuddy_snapshot():
    inputs = rb.load_inputs()
    return build_workbuddy_dual_channel_registration(
        http_model="client-default", cli_model="client-default",
        clients_doc=inputs["clients"], quota_policy=inputs["quota_policy"],
        http_auth_state="VERIFIED", cli_auth_state="VERIFIED",
        http_quota_state="KNOWN", cli_quota_state="KNOWN",
        http_availability="AVAILABLE", cli_availability="AVAILABLE",
    )["bindings"]


def _bound_row(snapshot, client_id):
    return next(row for row in snapshot["bindings"]
                if row["model_service"]["client_id"] == client_id)


def _make_real(row, execution_form="agent_runtime"):
    for level in rb.LEVELS:
        row["levels"][level] = {
            "ok": True, "state": rb.YES, "reasons": [],
            "blocked_by_previous": False,
        }
    row["reasons"] = []
    row["dispatch_facts"] = {
        "available": True, "auto_executable": True, "verified": True,
        "evidenced": True, "quota_known": True, "budget_positive": True,
    }
    row["agent_runtime"].update(
        adapter_id=row["agent_runtime"].get("adapter_id")
        or row["model_service"]["client_id"] + "-adapter",
        adapter_enabled=True, adapter_real_mode=True,
        registry_availability="AVAILABLE",
        execution_form=execution_form,
        supports_agent_file_edit=execution_form != "model_only",
    )
    row["model_service"].update(
        execution_scope="HOST_BROKER_E2E", auth_state="VERIFIED",
        quota_state="AVAILABLE")


class ExecutionResourceTests(unittest.TestCase):
    def test_public_defaults_are_discoverable_but_not_executable(self):
        view = er.discover(_public_snapshot())
        rows = {(r["client_id"], r["model_binding"]): r for r in view["resources"]}
        cn = rows[("workbuddy-cn", "UNBOUND")]
        http = rows[("workbuddy-cn-http", "UNBOUND")]
        manual = rows[("workbuddy-manual", "UNBOUND")]
        deepseek = rows[("deepseek", "BOUND")]
        self.assertEqual(cn["execution_class"], er.AGENT_RUNTIME)
        self.assertEqual(http["execution_class"], er.MODEL_ONLY)
        self.assertEqual(manual["execution_class"], er.MANUAL_HANDOFF)
        for row in (cn, http, deepseek):
            self.assertFalse(row["executable"])
            self.assertFalse(row["execution_verified"])
            self.assertEqual(row["model_binding"], "UNBOUND" if row is not deepseek else "BOUND")
        self.assertEqual(deepseek["execution_class"], er.AGENT_RUNTIME)
        self.assertFalse(deepseek["selectable"])
        self.assertIn("ADAPTER_DISABLED", deepseek["reasons"])
        self.assertEqual(view["counts"]["MANUAL_HANDOFF"], 1)

    def test_classification_is_declaration_driven(self):
        self.assertEqual(er.execution_class({"execution_form": "model_only"}),
                         er.MODEL_ONLY)
        self.assertEqual(er.execution_class({"supports_agent_file_edit": False}),
                         er.MODEL_ONLY)
        self.assertEqual(er.execution_class({"execution_form": "manual_handoff"}),
                         er.MANUAL_HANDOFF)
        self.assertEqual(er.execution_class({"adapter_kind": "local"}),
                         er.LOCAL)
        self.assertEqual(er.execution_class({}), er.AGENT_RUNTIME)

    def test_cost_boundary_unknown_blocks_real_dispatch(self):
        snapshot = copy.deepcopy(_workbuddy_snapshot())
        row = _bound_row(snapshot, "workbuddy-cn-http")
        _make_real(row)
        row["agent_runtime"]["cost_boundary"] = {
            "required": True, "status": "UNKNOWN", "channel": "MODEL_ONLY_HTTP"}
        snapshot["host_authorization"] = {"agent_runtime": True, "model_only": True}
        with self.assertRaises(ContractValidationError) as caught:
            er.resolve_execution_resource(
                snapshot, {"client_id": "workbuddy-cn-http",
                           "model_id": "client-default"},
                test_only=False, expected_artifacts=[])
        self.assertEqual(caught.exception.reason_code, "RESOURCE_NOT_READY")
        self.assertIn("COST_BOUNDARY_UNKNOWN", str(caught.exception))

    def test_model_only_cannot_promise_project_artifacts(self):
        snapshot = copy.deepcopy(_workbuddy_snapshot())
        row = _bound_row(snapshot, "workbuddy-cn-http")
        _make_real(row, execution_form="model_only")
        row["agent_runtime"]["cost_boundary"] = {"required": False, "status": "NOT_REQUIRED"}
        snapshot["host_authorization"] = {"agent_runtime": True, "model_only": True}
        with self.assertRaises(ContractValidationError) as caught:
            er.resolve_execution_resource(
                snapshot, {"client_id": "workbuddy-cn-http",
                           "model_id": "client-default"},
                test_only=True, expected_artifacts=["out.txt"])
        self.assertEqual(caught.exception.reason_code,
                         "MODEL_ONLY_FILE_EDIT_FORBIDDEN")
        # Empty output is allowed and class stays model-only.
        resolved = er.resolve_execution_resource(
            snapshot, {"client_id": "workbuddy-cn-http",
                       "model_id": "client-default"},
            test_only=True, expected_artifacts=[])
        self.assertEqual(resolved["execution_class"], er.MODEL_ONLY)

    def test_agent_runtime_without_file_edit_fact_is_rejected(self):
        snapshot = copy.deepcopy(_workbuddy_snapshot())
        row = _bound_row(snapshot, "workbuddy-cn")
        _make_real(row)
        row["agent_runtime"]["supports_agent_file_edit"] = None
        with self.assertRaises(ContractValidationError) as caught:
            er.resolve_execution_resource(
                snapshot, {"client_id": "workbuddy-cn",
                           "model_id": "client-default"},
                test_only=True, expected_artifacts=[])
        self.assertEqual(caught.exception.reason_code,
                         "EXECUTION_CLASS_MISMATCH")

    def test_auto_does_not_pick_first_of_two_channels(self):
        snapshot = copy.deepcopy(_workbuddy_snapshot())
        original = _bound_row(snapshot, "workbuddy-cn-http")
        _make_real(original, execution_form="model_only")
        row = copy.deepcopy(original)
        row["binding_key"] = row["model_service"]["service_id"] = "other-service"
        snapshot["bindings"].append(row)
        with self.assertRaises(ContractValidationError) as caught:
            er.select(snapshot, client_id="workbuddy-cn-http", model_id="client-default",
                      execution_class=er.MODEL_ONLY, allow_auto=True)
        self.assertEqual(caught.exception.reason_code, "RESOURCE_AMBIGUOUS")

    def test_domestic_catalog_never_confers_execution(self):
        from agenthub_orchestration.mcp_runtime import host_bindings
        rows = er.discover(host_bindings())["resources"]
        candidates = [r for r in rows if r["model_binding"] == "DISCOVERY_ONLY"]
        self.assertTrue(candidates)
        self.assertFalse(any(r["executable"] or r["selectable"] for r in candidates))
        for provider in ("deepseek", "hunyuan", "doubao-ark"):
            services = [r for r in candidates if r["client_id"] == provider]
            self.assertTrue(services)
            self.assertTrue(all(r["execution_class"] == er.MODEL_ONLY and
                                not r["supports_agent_file_edit"] for r in services))

    def test_manual_handoff_never_launches(self):
        snapshot = _public_snapshot()
        rows = er.discover(snapshot)["resources"]
        manual = next(r for r in rows if r["execution_class"] == er.MANUAL_HANDOFF)
        self.assertFalse(manual["executable"])
        self.assertEqual(manual["model_binding"], "UNBOUND")