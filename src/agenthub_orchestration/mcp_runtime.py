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
from .resources import resolve_binding
from .runtime import HostAttempt, WorkerExecutor
from .usage import build_usage_accounting, process_launch_count, provider_request_count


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


class Invocation:
    """A single MCP dispatch whose authority is computed by the host.

    ``decision`` is the existing unified authorization document
    (``provider_cli.inspect_project_authorization``).  The invocation does not
    turn a boolean into a grant: :meth:`prepare` builds a server-side snapshot,
    which re-resolves the signed lease/trust-root behind the decision and mints
    an attempt-bound approval epoch.  Nothing here is read from caller JSON.
    """

    def __init__(self, project, provider, model, decision, *, kind="coding",
                 prompt="Check authorization", inputs=None, outputs=None, timeout=180):
        token = secrets.token_hex(12)
        self.run_id = "mcp-" + token
        self.project = Path(project).resolve()
        self.provider = provider
        self.model = model
        self.kind = kind
        self.decision = decision if isinstance(decision, dict) else {"authorized": False}
        self.plane = SharedControlPlane()
        self.router = OrchestrationRouter(self.plane)
        self.test = host_test_only(provider)
        self.snapshot: dict | None = None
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
            "target": dict(client_id=provider, model_id=model),
            "budget": dict(unit="launches", max_launches=1), "timeout_seconds": timeout,
            "payload": dict(prompt=prompt, inputs=inputs or [], expected_artifacts=outputs or []),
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
        identity = self.task["identity"]
        payload = self.task["payload"]
        service_id = None
        if self.decision.get("authorized") is True:
            try:
                if target["client_id"] not in ("codex", "antigravity-cli"):
                    raise ContractValidationError("RESOURCE_NOT_READY", "unsupported owner adapter")
                binding = resolve_binding(host_bindings(), target, test_only=self.test)
                target["service_id"] = service_id = binding["binding_key"]
            except Exception as exc:
                return make_result_contract(
                    layer=self.task["layer"], operation="prepare", identity=self.task["identity"],
                    adapter_id="mcp-host", model_id=target["model_id"], test_only=self.test,
                    status="BLOCKED", reason_code="RESOURCE_NOT_READY",
                    data={"binding_code": getattr(exc, "reason_code", type(exc).__name__)})
        try:
            self.snapshot = build_authority_snapshot(
                self.project, provider=target["client_id"], model_id=target["model_id"],
                decision=self.decision, service_id=service_id, operation_kind="coding",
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
        if self.snapshot is None:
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
        self.plane.executor = WorkerExecutor(
            project, lookup=lambda key: grant if key == self.run_id else None,
            bindings=host_bindings, control_plane=self.plane)
        result = self.router.execute(self.run_id, caller_id="mcp-host", layer=task["layer"])
        accounting = ((result.get("ext") or {}).get("usage_accounting")
                      or build_usage_accounting(
                          receipt=receipt or None, test_only=self.test,
                          adapter_kind=self.task["identity"]["client_id"],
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