"""One server-created lightweight attempt per MCP request. No caller grants."""
from __future__ import annotations

import secrets

from agenthub_workers.storage import read_json
from agenthub_model_router import policy, resource_binding
from .contracts import CONTRACT_VERSION, TASK_CONTRACT_SCHEMA, ContractValidationError
from .control_plane import OrchestrationRouter, SharedControlPlane
from .host_profile import ProductHostProfile
from .resources import resolve_binding
from .runtime import HostAttempt, WorkerExecutor


def host_bindings():
    from agenthub_ext import paths, registry

    inputs = resource_binding.load_inputs()
    matrix = read_json(paths.evidence_root() / "capability_matrix.json", default=None)
    if isinstance(matrix, dict) and matrix.get("schema") == registry.SCHEMA:
        inputs["registry"] = matrix
    return resource_binding.build_bindings(**inputs, policy=policy.load())


def host_test_only(provider):
    # Only a test host can substitute this port. No stdio argument enables it.
    return False


_PRODUCT_PROFILE = ProductHostProfile()


class Invocation:
    def __init__(self, provider, model, authorized, *, kind="coding", prompt="Check authorization",
                 inputs=None, outputs=None, timeout=180, profile=None):
        token = secrets.token_hex(12)
        self.run_id = "mcp-" + token
        # Host-minted epoch for this attempt. It is never parsed from caller
        # JSON; F8 requires the task epoch and the host attempt epoch to match.
        self.epoch = "mcp-epoch-" + token
        self.plane = SharedControlPlane()
        self.router = OrchestrationRouter(self.plane)
        # The profile is chosen when the host process is constructed. MCP
        # request arguments never reach this attribute.
        self.profile = profile if profile is not None else _PRODUCT_PROFILE
        self.test = self.profile.test_only(provider)
        self.task = {
            "schema": TASK_CONTRACT_SCHEMA, "version": CONTRACT_VERSION,
            "layer": "LIGHTWEIGHT_INVOKE", "operation": "prepare",
            "identity": dict(task_id=self.run_id, leader_task_id=self.run_id, run_id=self.run_id,
                             attempt_id="att-" + token, client_id=provider,
                             plan_id="agenthub_mcp_dispatch", step_id="mcp_dispatch_" + kind),
            "caller": dict(role="LEADER", caller_id="mcp-host", planning_depth=0),
            "authority": dict(permission_state="VERIFIED" if authorized is True else "DENIED",
                              identity_state="VERIFIED", quota_state="VERIFIED",
                              execution_tier="TEST_ONLY" if self.test else "LOCAL_TRUSTED_OWNER",
                              approval_epoch=None if self.test else self.epoch),
            "target": dict(client_id=provider, model_id=model),
            "budget": dict(unit="launches", max_launches=1), "timeout_seconds": timeout,
            "payload": dict(prompt=prompt, inputs=inputs or [], expected_artifacts=outputs or []),
        }

    def prepare(self):
        target = self.task["target"]
        try:
            if self.task["authority"]["permission_state"] == "VERIFIED":
                if target["client_id"] not in ("codex", "antigravity-cli"):
                    raise ContractValidationError("RESOURCE_NOT_READY", "unsupported owner adapter")
                binding = resolve_binding(self.profile.bindings(), target, test_only=self.test)
                target["service_id"] = binding["binding_key"]
        except Exception as exc:
            from .contracts import make_result_contract
            return make_result_contract(
                layer=self.task["layer"], operation="prepare", identity=self.task["identity"],
                adapter_id="mcp-host", model_id=target["model_id"], test_only=self.test,
                status="BLOCKED", reason_code="RESOURCE_NOT_READY",
                data={"binding_code": getattr(exc, "reason_code", type(exc).__name__)})
        return self.router.evaluate(self.task)

    def execute(self, project, effort, delivery_tree):
        task = dict(self.task, operation="start")
        receipt = {}
        grant = HostAttempt(task, task["target"]["service_id"],
                            current_epoch=None if self.test else self.epoch,
                            delivery_tree=delivery_tree,
                            effort=effort, on_receipt=receipt.update)
        self.plane.executor = WorkerExecutor(
            project, lookup=lambda key: grant if key == self.run_id else None,
            bindings=self.profile.bindings, control_plane=self.plane,
            test_owner_admission=self.profile.test_owner_admission)
        result = self.router.execute(self.run_id, caller_id="mcp-host", layer=task["layer"])
        count = receipt.get("model_requests")
        if count is None:
            if self.test or receipt.get("launch_started") is False:
                count = 0
            elif receipt.get("launch_started") is True:
                count = 1
            elif not receipt and result["status"] != "UNCERTAIN":
                count = 0
        return dict(receipt, status=result["status"], orchestration=result,
                    reason_code=receipt.get("reason_code") if receipt.get("status") == result["status"]
                    else result["reason_code"], model_requests=count,
                    run_id=self.run_id, attempt_id=task["identity"]["attempt_id"],
                    artifacts=result.get("evidence") or [])
