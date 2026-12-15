"""Shared Control Plane ports, read-only adapters, and OrchestrationRouter.

Defines provider-agnostic Protocol boundaries for:
- ``AgentRegistryPort`` (adapted from ``agenthub_ext.registry``)
- ``ModelCatalogPort`` (adapted from ``agenthub_model_router.catalog``)
- ``TaskCenterPort`` (adapted from ``agenthub_task_center.model``)
- ``LaunchBrokerPort`` (satisfied by ``agenthub_workers.broker_port.HostLaunchBrokerPort``)

The ``OrchestrationRouter`` provides a real, runnable, fail-closed vertical
slice for admitting an ``agenthub.agent-task/1`` across either
``LIGHTWEIGHT_INVOKE`` or ``FULL_GOVERNANCE`` without making any real model or
provider requests.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from agenthub_model_router import catalog as model_catalog_mod
from agenthub_workers.security_tier import ExecutionTier

from .contracts import (
    ContractValidationError,
    make_result_contract,
    unknown_usage,
    unverified_claim,
    validate_task_contract,
)


@runtime_checkable
class AgentRegistryPort(Protocol):
    def list_agents(self) -> list[dict[str, Any]]: ...
    def get_agent(self, client_id: str) -> dict[str, Any] | None: ...


@runtime_checkable
class ModelCatalogPort(Protocol):
    def list_services(self) -> list[dict[str, Any]]: ...
    def find_service(self, service_or_model: str) -> dict[str, Any] | None: ...


@runtime_checkable
class TaskCenterPort(Protocol):
    def list_tasks(self) -> list[dict[str, Any]]: ...
    def get_task(self, task_id: str, *, source_id: str | None = None) -> dict[str, Any] | None: ...


@runtime_checkable
class LaunchBrokerPort(Protocol):
    def doctor(self) -> dict[str, Any]: ...
    def prepare(self, request: dict[str, Any]) -> dict[str, Any]: ...
    def start(self, prepared: dict[str, Any]) -> dict[str, Any]: ...
    def poll(self, handle: dict[str, Any]) -> dict[str, Any]: ...
    def cancel(self, handle: dict[str, Any]) -> dict[str, Any]: ...
    def reconcile(self, handle: dict[str, Any]) -> dict[str, Any]: ...
    def cleanup(self, handle: dict[str, Any]) -> dict[str, Any]: ...


class ExtRegistryAdapter:
    """Read-only adapter over an ``agenthub_ext.registry`` capability matrix."""

    def __init__(self, matrix: dict[str, Any]):
        self._matrix = matrix if isinstance(matrix, dict) else {}

    def list_agents(self) -> list[dict[str, Any]]:
        return list(self._matrix.get("clients") or [])

    def get_agent(self, client_id: str) -> dict[str, Any] | None:
        needle = str(client_id or "").strip().lower()
        for record in self._matrix.get("clients") or []:
            if str(record.get("client_id") or "").strip().lower() == needle:
                return record
        return None


class ModelRouterCatalogAdapter:
    """Read-only adapter over an ``agenthub_model_router.catalog`` document."""

    def __init__(self, catalog_doc: dict[str, Any]):
        self._catalog = catalog_doc if isinstance(catalog_doc, dict) else {}

    def list_services(self) -> list[dict[str, Any]]:
        return list(self._catalog.get("services") or [])

    def find_service(self, service_or_model: str) -> dict[str, Any] | None:
        return model_catalog_mod.find(self._catalog, service_or_model)


class TaskCenterCollectionAdapter:
    """Read-only adapter over an ``agenthub_task_center.model`` collection."""

    def __init__(self, collection: dict[str, Any]):
        self._collection = collection if isinstance(collection, dict) else {}

    def list_tasks(self) -> list[dict[str, Any]]:
        return list(self._collection.get("tasks") or [])

    def get_task(self, task_id: str, *, source_id: str | None = None) -> dict[str, Any] | None:
        for item in self._collection.get("tasks") or []:
            if item.get("task_id") != task_id:
                continue
            if source_id is not None and item.get("source") != source_id:
                continue
            return item
        return None


class ExecutorPort(Protocol):
    def execute(self, task_id: str, *, caller_id: str, layer: str) -> dict: ...


@dataclass
class SharedControlPlane:
    """Shared read/gate control plane consumed by both orchestration layers."""

    agent_registry: AgentRegistryPort | None = None
    model_catalog: ModelCatalogPort | None = None
    task_center: TaskCenterPort | None = None
    launch_broker: LaunchBrokerPort | None = None
    executor: ExecutorPort | None = None


class OrchestrationRouter:
    """Fail-closed admission router for ``LIGHTWEIGHT_INVOKE`` and ``FULL_GOVERNANCE``.

    evaluate() does not spawn processes or perform provider/model requests. It evaluates
    the contract and control-plane gates and emits a validated
    ``agenthub.agent-result/1`` admission decision.
    """

    adapter_id = "agenthub-orchestration-router"

    def __init__(self, control_plane: SharedControlPlane | None = None):
        self.control_plane = control_plane or SharedControlPlane()

    def execute(self, task_id: str, *, caller_id: str, layer: str = "FULL_GOVERNANCE") -> dict:
        """Execute by host-bound ID only. evaluate() is a preview, never a capability."""
        executor = self.control_plane.executor
        if executor is None:
            raise ContractValidationError("PERMISSION_DENIED", "no host executor bound")
        return executor.execute(task_id, caller_id=caller_id, layer=layer)

    @staticmethod
    def _fallback_identity(raw_task: Any, *, operation: str) -> dict[str, Any]:
        from agenthub_workers.ids import ID_RE

        ident = raw_task.get("identity") if isinstance(raw_task, dict) and isinstance(raw_task.get("identity"), dict) else {}

        def _safe_id(key: str, *, allow_none: bool) -> str | None:
            val = ident.get(key)
            if isinstance(val, str) and ID_RE.fullmatch(val):
                return val
            return None if allow_none else "UNKNOWN"

        is_doctor = operation == "doctor"
        task_id = _safe_id("task_id", allow_none=is_doctor)
        leader_id = _safe_id("leader_task_id", allow_none=True) or task_id
        return {
            "leader_task_id": leader_id,
            "plan_id": _safe_id("plan_id", allow_none=is_doctor),
            "step_id": _safe_id("step_id", allow_none=is_doctor),
            "run_id": _safe_id("run_id", allow_none=is_doctor),
            "attempt_id": _safe_id("attempt_id", allow_none=is_doctor),
            "task_id": task_id,
            "client_id": _safe_id("client_id", allow_none=False),
        }

    def evaluate(self, raw_task: dict[str, Any]) -> dict[str, Any]:
        """Validate and admit a task contract against the Shared Control Plane."""
        try:
            task = validate_task_contract(raw_task)
        except ContractValidationError as exc:
            layer = (
                str(raw_task.get("layer")).upper()
                if isinstance(raw_task, dict) and str(raw_task.get("layer") or "").upper() in ("LIGHTWEIGHT_INVOKE", "FULL_GOVERNANCE")
                else "LIGHTWEIGHT_INVOKE"
            )
            op = (
                raw_task.get("operation")
                if isinstance(raw_task, dict) and raw_task.get("operation") in (
                    "doctor", "prepare", "start", "poll", "cancel", "reconcile", "collect_artifacts", "cleanup"
                )
                else "doctor"
            )
            status = (
                "BLOCKED"
                if exc.reason_code in (
                    "PERMISSION_UNKNOWN", "PERMISSION_DENIED", "IDENTITY_UNKNOWN",
                    "MODEL_UNKNOWN", "QUOTA_UNKNOWN", "APPROVAL_EPOCH_REQUIRED",
                )
                else "REJECTED"
            )
            return make_result_contract(
                layer=layer,
                operation=op,
                status=status,
                reason_code=exc.reason_code,
                reason_detail=exc.detail,
                identity=self._fallback_identity(raw_task, operation=op),
                adapter_id=self.adapter_id,
                usage=unknown_usage(),
                verification=unverified_claim(test_only=True),
                test_only=True,
                data={"errors": exc.errors},
            )

        layer = task["layer"]
        operation = task["operation"]
        ident = task["identity"]
        target = task["target"]
        authority = task["authority"]
        test_only = authority["execution_tier"] == ExecutionTier.TEST_ONLY.value

        # 1. Task Center UNCERTAIN anti-replay gate (FULL_GOVERNANCE or any wired Task Center)
        if operation == "start" and self.control_plane.task_center is not None and ident.get("task_id"):
            existing = self.control_plane.task_center.get_task(ident["task_id"])
            if existing and str(existing.get("state") or "").upper() == "UNCERTAIN":
                return make_result_contract(
                    layer=layer,
                    operation=operation,
                    status="UNCERTAIN",
                    reason_code="UNCERTAIN_REPLAY_FORBIDDEN",
                    reason_detail="Task Center reports task is UNCERTAIN; reconcile is required before any new attempt",
                    identity=ident,
                    adapter_id=self.adapter_id,
                    model_id=target.get("model_id"),
                    usage=unknown_usage(),
                    verification=unverified_claim(test_only=test_only),
                    test_only=test_only,
                    replay_allowed=False,
                    reconcile_required=True,
                )

        # 2. Agent Registry gate (non-local workers when registry is wired)
        client_id = target["client_id"]
        if client_id != "local" and self.control_plane.agent_registry is not None:
            agent = self.control_plane.agent_registry.get_agent(client_id)
            if agent is None:
                return make_result_contract(
                    layer=layer,
                    operation=operation,
                    status="BLOCKED",
                    reason_code="AGENT_NOT_REGISTERED",
                    reason_detail=f"agent {client_id!r} is not present in AgentRegistryPort",
                    identity=ident,
                    adapter_id=self.adapter_id,
                    model_id=target.get("model_id"),
                    usage=unknown_usage(),
                    verification=unverified_claim(test_only=test_only),
                    test_only=test_only,
                )
            availability = str(agent.get("availability") or "UNKNOWN").upper()
            if availability == "MANUAL_REQUIRED":
                return make_result_contract(
                    layer=layer,
                    operation=operation,
                    status="MANUAL_REQUIRED",
                    reason_code="MANUAL_ONLY",
                    reason_detail=f"agent {client_id!r} requires manual step before execution",
                    identity=ident,
                    adapter_id=self.adapter_id,
                    model_id=target.get("model_id"),
                    usage=unknown_usage(),
                    verification=unverified_claim(test_only=test_only),
                    test_only=test_only,
                    data={"blockers": list(agent.get("blockers") or [])},
                )
            if availability != "AVAILABLE":
                return make_result_contract(
                    layer=layer,
                    operation=operation,
                    status="BLOCKED",
                    reason_code="AGENT_UNAVAILABLE",
                    reason_detail=f"agent {client_id!r} availability is {availability}",
                    identity=ident,
                    adapter_id=self.adapter_id,
                    model_id=target.get("model_id"),
                    usage=unknown_usage(),
                    verification=unverified_claim(test_only=test_only),
                    test_only=test_only,
                    data={"blockers": list(agent.get("blockers") or [])},
                )

        # 3. Model Service Catalog gate (non-local workers when catalog is wired)
        resolved_service = None
        if client_id != "local" and self.control_plane.model_catalog is not None:
            lookup_key = target.get("service_id") or target.get("model_id") or ""
            resolved_service = self.control_plane.model_catalog.find_service(lookup_key)
            if (resolved_service is None or resolved_service.get("client_id") != client_id
                    or (target.get("service_id") and resolved_service.get("service_id") != target["service_id"])
                    or (target.get("model_id") and resolved_service.get("model_id") != target["model_id"])):
                return make_result_contract(
                    layer=layer,
                    operation=operation,
                    status="BLOCKED",
                    reason_code="MODEL_UNKNOWN",
                    reason_detail=f"service/model {lookup_key!r} not found in ModelCatalogPort",
                    identity=ident,
                    adapter_id=self.adapter_id,
                    model_id=target.get("model_id"),
                    usage=unknown_usage(),
                    verification=unverified_claim(test_only=test_only),
                    test_only=test_only,
                )
            auth_state = str((resolved_service.get("auth") or {}).get("state") or "UNKNOWN").upper()
            if auth_state not in ("VERIFIED", "NOT_REQUIRED"):
                return make_result_contract(
                    layer=layer,
                    operation=operation,
                    status="BLOCKED",
                    reason_code="PERMISSION_UNKNOWN",
                    reason_detail=f"catalog auth state for {resolved_service['service_id']} is {auth_state}",
                    identity=ident,
                    adapter_id=self.adapter_id,
                    model_id=resolved_service.get("model_id"),
                    usage=unknown_usage(),
                    verification=unverified_claim(test_only=test_only),
                    test_only=test_only,
                )
            exec_verified = (resolved_service.get("execution") or {}).get("verified") is True
            if not exec_verified and not test_only:
                return make_result_contract(
                    layer=layer,
                    operation=operation,
                    status="BLOCKED",
                    reason_code="CLIENT_UNVERIFIED",
                    reason_detail=f"catalog execution.verified is false for {resolved_service['service_id']}",
                    identity=ident,
                    adapter_id=self.adapter_id,
                    model_id=resolved_service.get("model_id"),
                    usage=unknown_usage(),
                    verification=unverified_claim(test_only=test_only),
                    test_only=test_only,
                )

        # 4. Broker readiness gate (when broker is wired for prepare/start)
        broker_summary = None
        if operation in ("prepare", "start") and self.control_plane.launch_broker is not None:
            broker_doc = self.control_plane.launch_broker.doctor()
            broker_status = str(broker_doc.get("status") or "BLOCKED").upper()
            allowed_broker = {"SUPPORTED_TEST_ONLY", "READY", "SUPPORTED"} if test_only else {"READY", "SUPPORTED"}
            if broker_status not in allowed_broker or (
                    not test_only and broker_doc.get("test_only") is not False):
                return make_result_contract(
                    layer=layer,
                    operation=operation,
                    status="BLOCKED",
                    reason_code="LAUNCH_BROKER_UNAVAILABLE",
                    reason_detail=broker_doc.get("detail") or f"broker status {broker_status}",
                    identity=ident,
                    adapter_id=self.adapter_id,
                    model_id=target.get("model_id"),
                    usage=unknown_usage(),
                    verification=unverified_claim(test_only=test_only),
                    test_only=test_only,
                )
            broker_summary = {"status": broker_status, "test_only": bool(broker_doc.get("test_only", True))}

        admitted_status = "NEW" if operation == "doctor" else "PREPARED"
        return make_result_contract(
            layer=layer,
            operation=operation,
            status=admitted_status,
            reason_code="OK",
            reason_detail="contract and shared control plane gates satisfied (no real provider call executed)",
            identity=ident,
            adapter_id=self.adapter_id,
            model_id=(resolved_service or {}).get("model_id") or target.get("model_id"),
            session_id=task.get("session_id"),
            usage=unknown_usage(),
            verification=unverified_claim(test_only=test_only),
            budget=task["budget"],
            test_only=test_only,
            data={
                "admitted": True,
                "layer": layer,
                "service_id": (resolved_service or {}).get("service_id") or target.get("service_id"),
                "broker": broker_summary,
                "model_request": "NONE",
            },
        )


__all__ = [
    "AgentRegistryPort",
    "ExecutorPort",
    "ExtRegistryAdapter",
    "LaunchBrokerPort",
    "ModelCatalogPort",
    "ModelRouterCatalogAdapter",
    "OrchestrationRouter",
    "SharedControlPlane",
    "TaskCenterCollectionAdapter",
    "TaskCenterPort",
]
