"""One server-created lightweight attempt per MCP request. No caller grants."""
from __future__ import annotations

import secrets
from pathlib import Path

from agenthub_workers.storage import read_json
from agenthub_model_router import policy, resource_binding
from .authority import (AUTHORITY_UNAVAILABLE, authority_block, build_authority_snapshot,
                        contract_authority)
from .contracts import (CONTRACT_VERSION, REASON_CODES, TASK_CONTRACT_SCHEMA,
                        ContractValidationError, make_result_contract)
from .control_plane import OrchestrationRouter, SharedControlPlane
from .execution_resources import MODEL_ONLY, resolve_execution_resource
from .model_only import ModelOnlyExecutor
from .host_profile import ProductHostProfile
from .runtime import HostAttempt, WorkerExecutor
from .usage import build_usage_accounting, process_launch_count, provider_request_count


def host_authorization():
    """Host capability grant. Only a test/owner host may substitute this port."""
    return {"agent_runtime": False, "model_only": False, "local": True}


def host_model_only_port(project, resource):
    """Host-bound model-only transport. No default transport exists."""
    return None


def host_bindings():
    from agenthub_ext import paths, registry

    inputs = resource_binding.load_inputs()
    matrix = read_json(paths.evidence_root() / "capability_matrix.json", default=None)
    if isinstance(matrix, dict) and matrix.get("schema") == registry.SCHEMA:
        inputs["registry"] = matrix
    snapshot = resource_binding.build_bindings(**inputs, policy=policy.load())
    from agenthub_ext import domestic_resources
    snapshot["domestic_catalog"] = domestic_resources.to_e02_descriptors(
        domestic_resources.load())["resources"]
    snapshot["host_authorization"] = host_authorization()
    return snapshot


def host_test_only(provider):
    # Only a test host can substitute this port. No stdio argument enables it.
    return False


_PRODUCT_PROFILE = ProductHostProfile()


class Invocation:
    """A single MCP dispatch whose authority is computed by the host.

    ``decision`` is the existing unified authorization document
    (``provider_cli.inspect_project_authorization``).  The invocation does not
    turn a boolean into a grant: :meth:`prepare` builds a server-side snapshot,
    which re-resolves the signed lease/trust-root behind the decision and mints
    an attempt-bound approval epoch.  Nothing here is read from caller JSON.
    """

    def __init__(self, project, provider, model, decision, *, kind="coding",
                 prompt="Check authorization", inputs=None, outputs=None, timeout=180,
                 execution_class=None, service_id=None, output_schema=None, profile=None,
                 operation_kind="coding"):
        token = secrets.token_hex(12)
        self.run_id = "mcp-" + token
        self.project = Path(project).resolve()
        self.provider = provider
        self.model = model
        self.kind = kind
        self.operation_kind = operation_kind
        self.decision = decision if isinstance(decision, dict) else {"authorized": False}
        self.plane = SharedControlPlane()
        self.router = OrchestrationRouter(self.plane)
        # The profile is chosen when the host process is constructed. MCP
        # request arguments never reach this attribute.
        self.profile = profile if profile is not None else _PRODUCT_PROFILE
        self.test = self.profile.test_only(provider)
        self.expected_class = execution_class
        self.service_id = service_id
        self.resource = None
        self.execution_class = None
        target = dict(client_id=provider, model_id=model)
        if service_id:
            target["service_id"] = service_id
        payload = dict(prompt=prompt, inputs=inputs or [], expected_artifacts=outputs or [])
        if output_schema is not None:
            payload["output_schema"] = output_schema
        self.snapshot = None
        self.task = {
            "schema": TASK_CONTRACT_SCHEMA, "version": CONTRACT_VERSION,
            "layer": "LIGHTWEIGHT_INVOKE", "operation": "prepare",
            "identity": dict(task_id=self.run_id, leader_task_id=self.run_id, run_id=self.run_id,
                             attempt_id="att-" + token, client_id=provider,
                             plan_id="agenthub_mcp_dispatch", step_id="mcp_dispatch_" + kind),
            "caller": dict(role="LEADER", caller_id="mcp-host", planning_depth=0),
            "authority": dict(permission_state="UNKNOWN", identity_state="UNKNOWN",
                              quota_state="UNKNOWN",
                              execution_tier="TEST_ONLY" if self.test else "LOCAL_TRUSTED_OWNER",
                              approval_epoch=None),
            "target": target,
            "budget": dict(unit="launches", max_launches=1), "timeout_seconds": timeout,
            "payload": payload,
        }

    def _blocked(self, reason, *, snapshot=None, detail=None, extra=None):
        data = {"authority": authority_block(snapshot) if snapshot else None}
        if detail:
            data["detail"] = detail
        if extra:
            data.update(extra)
        return make_result_contract(
            layer=self.task["layer"], operation="prepare", identity=self.task["identity"],
            adapter_id="mcp-host", model_id=self.task["target"]["model_id"],
            test_only=self.test, status="BLOCKED", reason_code=reason,
            data=data)

    def prepare(self):
        target = self.task["target"]
        try:
            if self.decision.get("authorized") is True:
                binding = resolve_execution_resource(
                    self.profile.bindings(), target, test_only=self.test,
                    expected_artifacts=self.task["payload"]["expected_artifacts"])
                target["service_id"] = binding["binding_key"]
                self.resource = binding
                self.execution_class = binding["execution_class"]
                if self.expected_class and self.execution_class != self.expected_class:
                    raise ContractValidationError(
                        "EXECUTION_CLASS_MISMATCH",
                        "requested %s but resource is %s" % (
                            self.expected_class, self.execution_class))
                if self.execution_class == MODEL_ONLY and self.task["payload"]["expected_artifacts"]:
                    raise ContractValidationError(
                        "MODEL_ONLY_FILE_EDIT_FORBIDDEN",
                        "model-only execution cannot promise project artifacts")
        except Exception as exc:
            from .contracts import make_result_contract
            code = getattr(exc, "reason_code", "RESOURCE_NOT_READY")
            # A02 can emit internal resolution codes (for example
            # RESOURCE_NOT_FOUND) that are not part of the public result
            # contract.  Keep the detail in binding_code but never let the
            # fallback path crash while constructing a contract.
            if code not in REASON_CODES:
                code = "RESOURCE_NOT_READY"
            status = "MANUAL_REQUIRED" if code == "MANUAL_ONLY" else "BLOCKED"
            return make_result_contract(
                layer=self.task["layer"], operation="prepare", identity=self.task["identity"],
                adapter_id="mcp-host", model_id=target["model_id"], test_only=self.test,
                status=status, reason_code=code,
                data={"binding_code": getattr(exc, "reason_code", type(exc).__name__)})
        identity = self.task["identity"]
        payload = self.task["payload"]
        service_id = target.get("service_id")
        try:
            self.snapshot = build_authority_snapshot(
                self.project, provider=target["client_id"], model_id=target["model_id"],
                decision=self.decision, service_id=service_id, operation_kind=self.operation_kind,
                attempt_id=identity["attempt_id"],
                execution_tier=self.task["authority"]["execution_tier"],
                inputs=list(payload["inputs"]),
                expected_artifacts=list(payload["expected_artifacts"]),
                test_only=self.test,
            )
        except Exception as exc:  # noqa: BLE001 - fail closed, never fabricate
            return self._blocked(AUTHORITY_UNAVAILABLE,
                                 detail=f"{type(exc).__name__}: {str(exc)[:300]}")
        if self.snapshot.get("permission_state") != "VERIFIED":
            blocker = self.snapshot.get("blocker") or {}
            code = str(blocker.get("code") or "")
            reason = code if code in REASON_CODES else "PERMISSION_DENIED"
            return self._blocked(reason, snapshot=self.snapshot,
                                 detail=str(blocker.get("detail") or ""),
                                 extra={"authority_code": code or reason})
        self.task["authority"] = contract_authority(self.snapshot)
        return self.router.evaluate(self.task)

    def execute(self, project, effort, delivery_tree):
        if Path(project).resolve() != self.project:
            raise ContractValidationError("HOST_ATTEMPT_MISMATCH", "invocation project changed")
        if self.snapshot is None or self.snapshot.get("permission_state") != "VERIFIED":
            prepared = self.prepare()
            if prepared.get("status") != "PREPARED":
                return dict(prepared, status=prepared.get("status"), orchestration=prepared,
                            reason_code=prepared.get("reason_code"), model_requests=0,
                            usage_accounting=None, authority_snapshot=None,
                            run_id=self.run_id, attempt_id=self.task["identity"]["attempt_id"],
                            artifacts=[])
        task = dict(self.task, operation="start")
        receipt = {}
        grant = HostAttempt(task, task["target"]["service_id"],
                            current_epoch=self.snapshot.get("approval_epoch") if self.snapshot else None,
                            delivery_tree=delivery_tree,
                            effort=effort, on_receipt=receipt.update,
                            authority_snapshot=self.snapshot)
        if self.execution_class == MODEL_ONLY:
            port = host_model_only_port(project, self.resource)
            if port is None:
                from .contracts import make_result_contract
                result = make_result_contract(
                    layer=task["layer"], operation="start", identity=task["identity"],
                    adapter_id="model-only", model_id=task["target"]["model_id"],
                    test_only=self.test, budget=task["budget"], status="BLOCKED",
                    reason_code="RESOURCE_NOT_READY",
                    data={"code": "MODEL_ONLY_PORT_UNAVAILABLE"})
                return dict(status=result["status"], orchestration=result,
                            reason_code=result["reason_code"], model_requests=0,
                            run_id=self.run_id, attempt_id=task["identity"]["attempt_id"],
                            artifacts=result.get("evidence") or [])
            self.plane.executor = ModelOnlyExecutor(
                project, lookup=lambda key: grant if key == self.run_id else None,
                bindings=self.profile.bindings, port=port, control_plane=self.plane)
        else:
            self.plane.executor = WorkerExecutor(
                project, lookup=lambda key: grant if key == self.run_id else None,
                bindings=self.profile.bindings, control_plane=self.plane,
                test_owner_admission=self.profile.test_owner_admission)
        result = self.router.execute(self.run_id, caller_id="mcp-host", layer=task["layer"])
        accounting = ((result.get("ext") or {}).get("usage_accounting")
                      or build_usage_accounting(
                          receipt=receipt or None, test_only=self.test,
                          adapter_kind=("model_only" if self.execution_class == MODEL_ONLY
                                        else self.task["identity"]["client_id"]),
                          settlement=(receipt or {}).get("quota_settlement")))
        count = provider_request_count(accounting)
        return dict(receipt, status=result["status"], orchestration=result,
                    reason_code=receipt.get("reason_code") if receipt.get("status") == result["status"]
                    else result["reason_code"], model_requests=count,
                    process_launches=process_launch_count(accounting),
                    usage_accounting=accounting,
                    authority_snapshot=authority_block(self.snapshot) if self.snapshot else None,
                    run_id=self.run_id, attempt_id=task["identity"]["attempt_id"],
                    artifacts=result.get("evidence") or [])