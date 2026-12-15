"""Unidirectional compatibility adapters for ``agenthub.worker-result/1``.

Preserves 100% backward compatibility with existing ``agenthub_workers``
callers while enforcing the stricter R17 ``agenthub.agent-result/1`` and
``agenthub.agent-task/1`` invariants.

Mapping invariants:
1. ``from_worker_result_v1`` never upgrades ``test_only``,
   ``execution_verified``, ``auto_executable``, or ``production_eligible`` to
   ``True`` without explicit ``REAL_VERIFIED`` evidence.
2. Unmeasured usage defaults to ``usage.state == "UNKNOWN"`` with ``None``
   numeric fields (never ``0``).
3. ``UNCERTAIN`` always maps to ``replay_allowed=False`` and
   ``reconcile_required=True``.
4. ``doctor`` readiness statuses (``SUPPORTED`` / ``SUPPORTED_TEST_ONLY``)
   map to ``NEW`` with the original status recorded in
   ``data["worker_v1_status"]``.
5. ``to_worker_result_v1`` delegates to ``agenthub_workers.contract.make_envelope``
   and keeps all 20 ``RESULT_FIELDS`` intact.
"""

from __future__ import annotations

import copy
from typing import Any

from agenthub_workers.contract import (
    OPERATIONS,
    RESULT_FIELDS,
    SCHEMA as WORKER_RESULT_V1_SCHEMA,
    make_envelope,
)
from agenthub_workers.ids import validate_task as validate_worker_task_v1
from agenthub_workers.status import NO_REPLAY_STATUSES, STATUSES

from .contracts import (
    ContractValidationError,
    REASON_CODES,
    make_result_contract,
    unknown_usage,
    unverified_claim,
    validate_result_contract,
    validate_task_contract,
)

_DOCTOR_READINESS_STATUSES = frozenset({"SUPPORTED", "SUPPORTED_TEST_ONLY"})


def from_worker_result_v1(
    envelope: dict[str, Any],
    *,
    layer: str = "LIGHTWEIGHT_INVOKE",
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Map an ``agenthub.worker-result/1`` envelope to ``agenthub.agent-result/1``."""
    if not isinstance(envelope, dict):
        raise ContractValidationError("INPUT_INVALID", "worker-result/1 envelope must be an object")
    if envelope.get("schema") != WORKER_RESULT_V1_SCHEMA:
        raise ContractValidationError(
            "SCHEMA_VERSION_UNSUPPORTED",
            f"expected {WORKER_RESULT_V1_SCHEMA}, got {envelope.get('schema')!r}",
        )
    operation = envelope.get("operation")
    if operation not in OPERATIONS:
        raise ContractValidationError("INVALID_OPERATION", f"unknown worker-result/1 operation: {operation!r}")

    raw_status = str(envelope.get("status") or "").upper()
    data = copy.deepcopy(envelope.get("data")) if isinstance(envelope.get("data"), dict) else {}
    if raw_status in STATUSES:
        mapped_status = raw_status
    elif operation == "doctor" and raw_status in _DOCTOR_READINESS_STATUSES:
        mapped_status = "NEW"
        data["worker_v1_status"] = raw_status
    else:
        raise ContractValidationError("INVALID_STATUS", f"unsupported worker-result/1 status: {raw_status!r}")

    reason_code = envelope.get("reason_code")
    if not reason_code:
        reason_code = "OK" if mapped_status in ("NEW", "PREPARED", "RUNNING", "RESULT_READY") else "UNKNOWN_REQUIRES_RECONCILE"
    if reason_code not in REASON_CODES:
        raise ContractValidationError("INPUT_INVALID", f"unsupported worker-result/1 reason_code: {reason_code!r}")

    leader_task_id = envelope.get("leader_task_id")
    task_id = envelope.get("task_id") or leader_task_id
    identity = {
        "leader_task_id": leader_task_id,
        "plan_id": envelope.get("plan_id"),
        "step_id": envelope.get("step_id"),
        "run_id": envelope.get("run_id"),
        "attempt_id": envelope.get("attempt_id"),
        "task_id": task_id,
        "client_id": envelope.get("client_id"),
    }

    test_only = envelope.get("test_only") is not False
    replay_allowed = bool(data.get("replay_allowed", False))
    if mapped_status in NO_REPLAY_STATUSES:
        replay_allowed = False

    # Never upgrade verification claims from a legacy v1 envelope alone.
    verification = unverified_claim(test_only=test_only)

    return make_result_contract(
        layer=layer,
        operation=operation,
        status=mapped_status,
        reason_code=reason_code,
        reason_detail=envelope.get("reason_detail"),
        identity=identity,
        adapter_id=str(envelope.get("adapter_id") or "unknown-adapter"),
        client_version=envelope.get("client_version"),
        model_id=envelope.get("model_id"),
        session_id=envelope.get("session_id"),
        usage=usage if usage is not None else unknown_usage(),
        verification=verification,
        budget=envelope.get("budget") if isinstance(envelope.get("budget"), dict) else {},
        evidence=envelope.get("evidence") if isinstance(envelope.get("evidence"), list) else [],
        data=data,
        test_only=test_only,
        replay_allowed=replay_allowed,
        reconcile_required=(mapped_status == "UNCERTAIN"),
        next_attempt_required=bool(
            data.get("next_attempt_required", mapped_status in NO_REPLAY_STATUSES and mapped_status != "RUNNING")
        ),
    )


def to_worker_result_v1(result_contract: dict[str, Any]) -> dict[str, Any]:
    """Project a validated ``agenthub.agent-result/1`` down to ``agenthub.worker-result/1``."""
    validated = validate_result_contract(result_contract)
    ident = validated["identity"]
    data = copy.deepcopy(validated["data"])
    data["replay_allowed"] = validated["replay_allowed"]
    data["next_attempt_required"] = validated["next_attempt_required"]
    data["orchestration"] = {
        "schema": validated["schema"],
        "version": validated["version"],
        "layer": validated["layer"],
        "reconcile_required": validated["reconcile_required"],
        "usage": validated["usage"],
        "verification": validated["verification"],
    }
    envelope = make_envelope(
        validated["operation"],
        validated["status"],
        validated["adapter_id"],
        ident["client_id"],
        client_version=validated["client_version"],
        model_id=validated["model_id"],
        leader_task_id=ident["leader_task_id"],
        plan_id=ident["plan_id"],
        step_id=ident["step_id"],
        run_id=ident["run_id"],
        attempt_id=ident["attempt_id"],
        session_id=validated["session_id"],
        reason_code=validated["reason_code"],
        reason_detail=validated["reason_detail"],
        budget=validated["budget"],
        evidence=validated["evidence"],
        data=data,
    )
    envelope["test_only"] = validated["test_only"]
    envelope["production_eligible"] = validated["verification"]["production_eligible"]
    return {name: envelope[name] for name in RESULT_FIELDS}


def task_contract_to_worker_task(task_contract: dict[str, Any]) -> dict[str, Any]:
    """Validate an ``agenthub.agent-task/1`` and project it to legacy worker task shape."""
    validated = validate_task_contract(task_contract)
    ident = validated["identity"]
    payload = validated["payload"]
    worker_task: dict[str, Any] = {
        "task_id": ident["task_id"],
        "leader_task_id": ident["leader_task_id"],
        "plan_id": ident["plan_id"],
        "step_id": ident["step_id"],
        "run_id": ident["run_id"],
        "attempt_id": ident["attempt_id"],
        "client_id": ident["client_id"],
        "prompt": payload.get("prompt", ""),
        "inputs": list(payload.get("inputs") or []),
        "expected_artifacts": list(payload.get("expected_artifacts") or []),
    }
    if validated["budget"]:
        worker_task["budget"] = copy.deepcopy(validated["budget"])
    if validated["target"].get("model_id"):
        worker_task["model"] = validated["target"]["model_id"]
    if validated["session_id"]:
        worker_task["session_id"] = validated["session_id"]
    if validated["timeout_seconds"] is not None:
        worker_task["timeout_seconds"] = validated["timeout_seconds"]
    return validate_worker_task_v1(worker_task)


__all__ = [
    "WORKER_RESULT_V1_SCHEMA",
    "from_worker_result_v1",
    "task_contract_to_worker_task",
    "to_worker_result_v1",
]
