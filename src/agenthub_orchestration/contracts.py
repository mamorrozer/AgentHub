"""Provider-agnostic, versioned Task and Result Contracts for AgentHub R17.

Implements the shared contract core bridging the two orchestration layers:
- ``LIGHTWEIGHT_INVOKE``: bounded direct invocation (e.g. ``ah_*`` / CLI fastpath)
- ``FULL_GOVERNANCE``: ledger-backed, approval-epoch-gated execution

All contracts are fail-closed, redact credentials at every nesting level,
refuse unmeasured usage masquerading as zero, forbid ``UNCERTAIN`` replay,
forbid Worker -> Leader recursion, and enforce Carbon explicit-human-only rules.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

from agenthub_workers.contract import OPERATIONS, REDACTED, redact_text, safe_data
from agenthub_workers.ids import ID_RE
from agenthub_workers.security_tier import ExecutionTier
from agenthub_workers.status import NO_REPLAY_STATUSES, REASONS, STATUSES

TASK_CONTRACT_SCHEMA = "agenthub.agent-task/1"
RESULT_CONTRACT_SCHEMA = "agenthub.agent-result/1"
CONTRACT_VERSION = "1.0.0"

UNKNOWN_FIELD_POLICY = "REJECT"

ORCHESTRATION_LAYERS = ("LIGHTWEIGHT_INVOKE", "FULL_GOVERNANCE")
CALLER_ROLES = ("LEADER", "OPERATOR", "WORKER")
MODEL_SELECTION_MODES = ("AUTO", "EXPLICIT")
VERIFICATION_STATES = ("VERIFIED", "UNVERIFIED", "UNKNOWN", "DENIED")
USAGE_STATES = ("MEASURED", "REPORTED", "UNKNOWN")
EVIDENCE_TIERS = ("NONE", "SYNTHETIC", "REAL_VERIFIED")
EXECUTION_TIERS = tuple(tier.value for tier in ExecutionTier)

ORCHESTRATION_REASONS = (
    "SCHEMA_VERSION_UNSUPPORTED",
    "UNKNOWN_FIELD_REJECTED",
    "MISSING_REQUIRED_FIELD",
    "INVALID_OPERATION",
    "INVALID_STATUS",
    "INVALID_STATE_TRANSITION",
    "PERMISSION_UNKNOWN",
    "PERMISSION_DENIED",
    "IDENTITY_UNKNOWN",
    "MODEL_UNKNOWN",
    "QUOTA_UNKNOWN",
    "APPROVAL_EPOCH_REQUIRED",
    "CARBON_AUTO_ROUTE_FORBIDDEN",
    "WORKER_RECURSION_FORBIDDEN",
    "SUB_PLANNING_FORBIDDEN",
    "UNCERTAIN_REPLAY_FORBIDDEN",
    "UNMEASURED_USAGE_ZERO_FORBIDDEN",
    "UNVERIFIED_CLAIM_FORBIDDEN",
    "AGENT_NOT_REGISTERED",
    "AGENT_UNAVAILABLE",
    "RESOURCE_NOT_READY",
    "EXECUTION_CLASS_MISMATCH",
    "MODEL_ONLY_FILE_EDIT_FORBIDDEN",
    "MODEL_ONLY_RESULT_INVALID",
    "MANUAL_HANDOFF_REQUIRED",
    "LOCAL_EXECUTION_REQUIRED",
    "HOST_ATTEMPT_MISMATCH",
    "DISPATCH_BLOCKED",
    "WORKER_FAILURE",
    # R17-E04: authority snapshot + honest accounting (additive).
    "AUTHORITY_SNAPSHOT_REQUIRED",
    "AUTHORITY_SNAPSHOT_INVALID",
    "AUTHORITY_SNAPSHOT_MISMATCH",
    "AUTHORITY_SNAPSHOT_STALE",
    "AUTHORITY_UNAVAILABLE",
    "EVIDENCE_MODEL_MISMATCH",
    "EVIDENCE_CHANNEL_MISMATCH",
)

REASON_CODES = tuple(dict.fromkeys((*REASONS, *ORCHESTRATION_REASONS)))

TASK_REQUIRED_FIELDS = frozenset({
    "schema", "version", "layer", "operation",
    "identity", "caller", "authority", "target", "payload",
})
TASK_OPTIONAL_FIELDS = frozenset({"budget", "session_id", "timeout_seconds", "ext"})
TASK_ALLOWED_FIELDS = TASK_REQUIRED_FIELDS | TASK_OPTIONAL_FIELDS

RESULT_REQUIRED_FIELDS = frozenset({
    "schema", "version", "layer", "operation", "status",
    "reason_code", "identity", "adapter_id", "usage", "verification",
})
RESULT_OPTIONAL_FIELDS = frozenset({
    "client_version", "model_id", "session_id", "reason_detail",
    "replay_allowed", "reconcile_required", "next_attempt_required",
    "budget", "evidence", "data", "test_only", "ext",
})
RESULT_ALLOWED_FIELDS = RESULT_REQUIRED_FIELDS | RESULT_OPTIONAL_FIELDS

IDENTITY_REQUIRED_FOR_EXEC = (
    "task_id", "plan_id", "step_id", "run_id", "attempt_id", "client_id",
)
IDENTITY_ALLOWED_FIELDS = frozenset({
    "leader_task_id", "plan_id", "step_id", "run_id", "attempt_id",
    "task_id", "client_id",
})
CALLER_ALLOWED_FIELDS = frozenset({
    "role", "caller_id", "planning_depth", "allow_sub_planning", "creates_leader_task",
})
AUTHORITY_ALLOWED_FIELDS = frozenset({
    "permission_state", "identity_state", "quota_state",
    "execution_tier", "approval_epoch",
})
TARGET_ALLOWED_FIELDS = frozenset({
    "client_id", "service_id", "model_id", "selection_mode",
    "explicit_human_selection", "is_fallback", "is_escalation",
})
USAGE_ALLOWED_FIELDS = frozenset({
    "state", "input_tokens", "output_tokens", "total_tokens",
    "cost_usd", "currency", "evidence_ref",
})
VERIFICATION_ALLOWED_FIELDS = frozenset({
    "execution_verified", "auto_executable", "production_eligible", "evidence_tier",
})


class ContractValidationError(ValueError):
    """Fail-closed validation error carrying a stable reason code."""

    def __init__(self, reason_code: str, detail: str, *, errors: list[str] | None = None):
        super().__init__(f"{reason_code}: {detail}")
        self.reason_code = reason_code
        self.detail = detail
        self.errors = list(errors or [detail])


def _is_carbon_identifier(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    return "carbon" in value.strip().lower()


def _check_unknown_fields(obj: dict[str, Any], allowed: frozenset[str], context: str) -> None:
    unknown = sorted(set(obj.keys()) - allowed)
    if unknown:
        raise ContractValidationError(
            "UNKNOWN_FIELD_REJECTED",
            f"unknown fields in {context}: {', '.join(unknown)}",
            errors=[f"{context}.{k}" for k in unknown],
        )


def _check_required_fields(obj: dict[str, Any], required: frozenset[str], context: str) -> None:
    missing = sorted(k for k in required if k not in obj)
    if missing:
        raise ContractValidationError(
            "MISSING_REQUIRED_FIELD",
            f"missing required fields in {context}: {', '.join(missing)}",
            errors=[f"{context}.{k}" for k in missing],
        )


def _check_id(value: Any, field: str, *, allow_none: bool = False) -> str | None:
    if value is None and allow_none:
        return None
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise ContractValidationError(
            "INPUT_INVALID",
            f"{field} must be a valid coordination identifier",
        )
    return value


def _validate_identity(raw: Any, *, operation: str, strict_unknown_fields: bool) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ContractValidationError("INPUT_INVALID", "identity must be an object")
    if strict_unknown_fields:
        _check_unknown_fields(raw, IDENTITY_ALLOWED_FIELDS, "identity")
    is_doctor = operation == "doctor"
    if not is_doctor:
        missing = [k for k in IDENTITY_REQUIRED_FOR_EXEC if k not in raw or raw[k] is None]
        if missing:
            raise ContractValidationError(
                "MISSING_REQUIRED_FIELD",
                f"missing identity fields for {operation}: {', '.join(missing)}",
            )
    client_id = _check_id(raw.get("client_id"), "identity.client_id", allow_none=False)
    task_id = _check_id(raw.get("task_id"), "identity.task_id", allow_none=is_doctor)
    leader_raw = raw.get("leader_task_id")
    if leader_raw is None and task_id is not None:
        leader_task_id = task_id
    else:
        leader_task_id = _check_id(leader_raw, "identity.leader_task_id", allow_none=is_doctor)
    return {
        "leader_task_id": leader_task_id,
        "plan_id": _check_id(raw.get("plan_id"), "identity.plan_id", allow_none=is_doctor),
        "step_id": _check_id(raw.get("step_id"), "identity.step_id", allow_none=is_doctor),
        "run_id": _check_id(raw.get("run_id"), "identity.run_id", allow_none=is_doctor),
        "attempt_id": _check_id(raw.get("attempt_id"), "identity.attempt_id", allow_none=is_doctor),
        "task_id": task_id,
        "client_id": client_id,
    }


def _validate_caller(raw: Any, *, strict_unknown_fields: bool) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ContractValidationError("INPUT_INVALID", "caller must be an object")
    if strict_unknown_fields:
        _check_unknown_fields(raw, CALLER_ALLOWED_FIELDS, "caller")
    if "role" not in raw:
        raise ContractValidationError("MISSING_REQUIRED_FIELD", "caller.role is required")
    role = str(raw["role"]).upper()
    if role not in CALLER_ROLES:
        raise ContractValidationError("INPUT_INVALID", f"unsupported caller.role: {role}")
    depth = raw.get("planning_depth", 0 if role != "WORKER" else 1)
    if type(depth) is not int or depth < 0:
        raise ContractValidationError("INPUT_INVALID", "caller.planning_depth must be a non-negative int")
    allow_sub = raw.get("allow_sub_planning", False)
    if type(allow_sub) is not bool:
        raise ContractValidationError("INPUT_INVALID", "caller.allow_sub_planning must be a boolean")
    creates_leader = raw.get("creates_leader_task", False)
    if type(creates_leader) is not bool:
        raise ContractValidationError("INPUT_INVALID", "caller.creates_leader_task must be a boolean")

    # Anti-recursion invariants: Workers cannot spawn Leaders or sub-plan.
    if role == "WORKER":
        if creates_leader:
            raise ContractValidationError(
                "WORKER_RECURSION_FORBIDDEN",
                "WORKER caller must not create Leader tasks",
            )
        if allow_sub:
            raise ContractValidationError(
                "SUB_PLANNING_FORBIDDEN",
                "WORKER caller must run with allow_sub_planning=false",
            )
        if depth < 1:
            raise ContractValidationError(
                "WORKER_RECURSION_FORBIDDEN",
                "WORKER caller must declare planning_depth >= 1",
            )

    caller_id = raw.get("caller_id")
    if caller_id is not None and (not isinstance(caller_id, str) or not caller_id.strip()):
        raise ContractValidationError("INPUT_INVALID", "caller.caller_id must be non-empty string or null")
    return {
        "role": role,
        "caller_id": caller_id,
        "planning_depth": depth,
        "allow_sub_planning": allow_sub,
        "creates_leader_task": creates_leader,
    }


def _validate_authority(
    raw: Any,
    *,
    layer: str,
    operation: str,
    client_id: str,
    strict_unknown_fields: bool,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ContractValidationError("INPUT_INVALID", "authority must be an object")
    if strict_unknown_fields:
        _check_unknown_fields(raw, AUTHORITY_ALLOWED_FIELDS, "authority")
    perm = str(raw.get("permission_state") or "UNKNOWN").upper()
    ident = str(raw.get("identity_state") or "UNKNOWN").upper()
    quota = str(raw.get("quota_state") or "UNKNOWN").upper()
    for field_name, val in (
        ("permission_state", perm),
        ("identity_state", ident),
        ("quota_state", quota),
    ):
        if val not in VERIFICATION_STATES:
            raise ContractValidationError("INPUT_INVALID", f"authority.{field_name} invalid: {val}")
    tier = str(raw.get("execution_tier") or ExecutionTier.TEST_ONLY.value)
    if tier not in EXECUTION_TIERS:
        raise ContractValidationError("EXECUTION_TIER_INVALID", f"unknown execution_tier: {tier}")
    epoch = raw.get("approval_epoch")
    if epoch is not None and (not isinstance(epoch, str) or not epoch.strip()):
        raise ContractValidationError("INPUT_INVALID", "authority.approval_epoch must be non-empty string or null")

    # Fail-closed checks for execution-initiating operations.
    if operation in ("prepare", "start"):
        if perm == "DENIED":
            raise ContractValidationError("PERMISSION_DENIED", "permission_state is DENIED")
        if perm != "VERIFIED":
            raise ContractValidationError("PERMISSION_UNKNOWN", f"permission_state is {perm}; fail-closed")
        if ident != "VERIFIED":
            raise ContractValidationError("IDENTITY_UNKNOWN", f"identity_state is {ident}; fail-closed")
        if client_id != "local" and quota != "VERIFIED":
            raise ContractValidationError("QUOTA_UNKNOWN", f"quota_state is {quota}; fail-closed for non-local worker")
        # 权威事实：任何非 TEST_ONLY 的执行发起都必须绑定非空审批纪元。
        # LIGHTWEIGHT owner 过去可与 HostAttempt.current_epoch 同时为 None 而
        # 通过相等比较（B07 F8）；此处先 fail-closed，再由 runtime 校验相等。
        if tier != ExecutionTier.TEST_ONLY.value and not epoch:
            raise ContractValidationError(
                "APPROVAL_EPOCH_REQUIRED",
                f"non-TEST_ONLY {layer} prepare/start requires non-empty authority.approval_epoch",
            )
        if layer == "FULL_GOVERNANCE" and not epoch:
            raise ContractValidationError(
                "APPROVAL_EPOCH_REQUIRED",
                "FULL_GOVERNANCE prepare/start requires non-empty authority.approval_epoch",
            )

    return {
        "permission_state": perm,
        "identity_state": ident,
        "quota_state": quota,
        "execution_tier": tier,
        "approval_epoch": epoch,
    }


def _validate_target(
    raw: Any,
    *,
    operation: str,
    identity_client_id: str,
    strict_unknown_fields: bool,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ContractValidationError("INPUT_INVALID", "target must be an object")
    if strict_unknown_fields:
        _check_unknown_fields(raw, TARGET_ALLOWED_FIELDS, "target")
    client_id = _check_id(raw.get("client_id") or identity_client_id, "target.client_id")
    if client_id != identity_client_id:
        raise ContractValidationError("INPUT_INVALID", "target.client_id must match identity.client_id")
    service_id = raw.get("service_id")
    model_id = raw.get("model_id")
    if service_id is not None and (not isinstance(service_id, str) or not service_id.strip()):
        raise ContractValidationError("INPUT_INVALID", "target.service_id must be non-empty string or null")
    if model_id is not None and (not isinstance(model_id, str) or not model_id.strip()):
        raise ContractValidationError("INPUT_INVALID", "target.model_id must be non-empty string or null")

    selection_mode = str(raw.get("selection_mode") or "AUTO").upper()
    if selection_mode not in MODEL_SELECTION_MODES:
        raise ContractValidationError("INPUT_INVALID", f"invalid target.selection_mode: {selection_mode}")
    explicit_human = raw.get("explicit_human_selection", False)
    is_fallback = raw.get("is_fallback", False)
    is_escalation = raw.get("is_escalation", False)
    for flag_name, flag_val in (
        ("explicit_human_selection", explicit_human),
        ("is_fallback", is_fallback),
        ("is_escalation", is_escalation),
    ):
        if type(flag_val) is not bool:
            raise ContractValidationError("INPUT_INVALID", f"target.{flag_name} must be boolean")

    # Carbon guard: never auto-routed, never fallback, never escalation.
    if _is_carbon_identifier(model_id) or _is_carbon_identifier(service_id):
        if selection_mode != "EXPLICIT" or not explicit_human or is_fallback or is_escalation:
            raise ContractValidationError(
                "CARBON_AUTO_ROUTE_FORBIDDEN",
                "Carbon models require EXPLICIT selection_mode with explicit_human_selection=true "
                "and may never be used for auto-routing, fallback, or escalation",
            )

    if operation in ("prepare", "start") and client_id != "local" and not model_id:
        raise ContractValidationError(
            "MODEL_UNKNOWN",
            "non-local prepare/start requires an explicit target.model_id",
        )

    return {
        "client_id": client_id,
        "service_id": service_id,
        "model_id": model_id,
        "selection_mode": selection_mode,
        "explicit_human_selection": explicit_human,
        "is_fallback": is_fallback,
        "is_escalation": is_escalation,
    }


def _validate_usage(raw: Any, *, strict_unknown_fields: bool) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ContractValidationError("INPUT_INVALID", "usage must be an object")
    if strict_unknown_fields:
        _check_unknown_fields(raw, USAGE_ALLOWED_FIELDS, "usage")
    state = str(raw.get("state") or "UNKNOWN").upper()
    if state not in USAGE_STATES:
        raise ContractValidationError("INPUT_INVALID", f"usage.state invalid: {state}")

    numeric_keys = ("input_tokens", "output_tokens", "total_tokens", "cost_usd")
    if state == "UNKNOWN":
        for key in numeric_keys:
            if raw.get(key) is not None:
                raise ContractValidationError(
                    "UNMEASURED_USAGE_ZERO_FORBIDDEN",
                    f"usage.{key} must be null when usage.state is UNKNOWN (never fill 0)",
                )
        return {
            "state": "UNKNOWN",
            "input_tokens": None,
            "output_tokens": None,
            "total_tokens": None,
            "cost_usd": None,
            "currency": raw.get("currency"),
            "evidence_ref": None,
        }

    # MEASURED and REPORTED usage require evidence_ref and valid non-negative numbers.
    evidence_ref = raw.get("evidence_ref")
    if not isinstance(evidence_ref, str) or not evidence_ref.strip():
        raise ContractValidationError(
            "INPUT_INVALID",
            "usage.evidence_ref is required when usage.state is MEASURED or REPORTED",
        )
    out = {"state": state, "currency": raw.get("currency"), "evidence_ref": evidence_ref.strip()}
    for key in numeric_keys:
        val = raw.get(key)
        if val is None:
            out[key] = None
            continue
        if isinstance(val, bool) or not isinstance(val, (int, float)) or val < 0:
            raise ContractValidationError("INPUT_INVALID", f"usage.{key} must be a non-negative number or null")
        out[key] = val
    return out


def _validate_verification(
    raw: Any,
    *,
    test_only: bool,
    evidence: list[Any],
    strict_unknown_fields: bool,
    attestation: Any = None,
    identity: dict[str, Any] | None = None,
    model_id: str | None = None,
    service_id: str | None = None,
    project_root: str | None = None,
    approval_epoch: str | None = None,
) -> dict[str, Any]:
    """校验 verification 数据块（结构层）。

    权威事实层：任何 ``execution_verified`` / ``auto_executable`` /
    ``production_eligible`` 的 True 断言，以及 ``evidence_tier=REAL_VERIFIED``，
    都必须来自通过验签的 attestation（由 ``_verification_from_attestation``
    生成），**不能**由调用方自填字段 + 任意 evidence 构造。
    """
    if not isinstance(raw, dict):
        raise ContractValidationError("INPUT_INVALID", "verification must be an object")
    if strict_unknown_fields:
        _check_unknown_fields(raw, VERIFICATION_ALLOWED_FIELDS, "verification")
    exec_v = raw.get("execution_verified", False)
    auto_v = raw.get("auto_executable", False)
    prod_v = raw.get("production_eligible", False)
    for name, val in (
        ("execution_verified", exec_v),
        ("auto_executable", auto_v),
        ("production_eligible", prod_v),
    ):
        if type(val) is not bool:
            raise ContractValidationError("INPUT_INVALID", f"verification.{name} must be boolean")
    tier = str(raw.get("evidence_tier") or ("SYNTHETIC" if test_only else "NONE")).upper()
    if tier not in EVIDENCE_TIERS:
        raise ContractValidationError("INPUT_INVALID", f"verification.evidence_tier invalid: {tier}")

    any_claimed = exec_v or auto_v or prod_v
    # 权威事实：REAL_VERIFIED 断言只能由验证通过的 attestation 提供。
    trusted = (_verification_from_attestation(
        attestation, identity=identity, model_id=model_id, service_id=service_id,
        project_root=project_root, approval_epoch=approval_epoch)
        if attestation is not None else None)
    if trusted is not None and test_only:
        # 合成路径永远不能升级为真实验证。
        raise ContractValidationError(
            "UNVERIFIED_CLAIM_FORBIDDEN",
            "test_only result cannot carry REAL_VERIFIED attestation",
        )
    if trusted is not None:
        from .evidence import _artifacts_digest
        if _artifacts_digest(evidence) != attestation.get("artifacts_digest"):
            raise ContractValidationError(
                "UNVERIFIED_CLAIM_FORBIDDEN",
                "attestation artifacts do not match the result evidence",
            )
    if trusted is not None:
        # 调用方自填断言必须与权威产物一致，否则视为伪造。
        if any_claimed and not (exec_v == trusted["execution_verified"]
                                and auto_v == trusted["auto_executable"]
                                and prod_v == trusted["production_eligible"]
                                and tier == trusted["evidence_tier"]):
            raise ContractValidationError(
                "UNVERIFIED_CLAIM_FORBIDDEN",
                "verification claims must match the verified attestation",
            )
        return dict(trusted)
    if any_claimed or tier == "REAL_VERIFIED":
        raise ContractValidationError(
            "UNVERIFIED_CLAIM_FORBIDDEN",
            "verified claims/REAL_VERIFIED require a signed, host-attested execution evidence",
        )
    return {
        "execution_verified": False,
        "auto_executable": False,
        "production_eligible": False,
        "evidence_tier": tier,
    }


def unknown_usage() -> dict[str, Any]:
    """Canonical honest representation for unmeasured token/cost usage."""
    return {
        "state": "UNKNOWN",
        "input_tokens": None,
        "output_tokens": None,
        "total_tokens": None,
        "cost_usd": None,
        "currency": None,
        "evidence_ref": None,
    }


def unverified_claim(*, test_only: bool = True) -> dict[str, Any]:
    """Canonical honest verification block with no unverified assertions."""
    return {
        "execution_verified": False,
        "auto_executable": False,
        "production_eligible": False,
        "evidence_tier": "SYNTHETIC" if test_only else "NONE",
    }


def _verification_from_attestation(
    attestation: Any, *, identity: dict[str, Any] | None = None,
    model_id: str | None = None, service_id: str | None = None,
    project_root: str | None = None, approval_epoch: str | None = None,
) -> dict[str, Any] | None:
    """把已验签的 attestation 转成 verification 块（延迟导入避免循环）。

    token 由宿主用权威密钥签发，签发时已绑定身份/项目/模型/通道/epoch；
    此处做自包含复验，并在提供 ``identity`` 时交叉校验 token 身份与 result
    身份，防止调用方拿"为其它任务签发的合法 token"给当前 result 背书。
    """
    from .evidence import (
        ATTESTATION_SCHEMA,
        IDENTITY_KEYS,
        verification_from_attestation,
    )
    try:
        verified = verification_from_attestation(attestation)
    except Exception:
        raise ContractValidationError(
            "UNVERIFIED_CLAIM_FORBIDDEN",
            "attestation is not a valid signed execution-evidence token",
        )
    if attestation.get("schema") != ATTESTATION_SCHEMA:
        # Legacy v1 tokens cannot name a model or channel; they must not back
        # a REAL_VERIFIED result whose execution identity is model-bound.
        raise ContractValidationError(
            "UNVERIFIED_CLAIM_FORBIDDEN",
            "execution evidence must be v2 and bind model/channel",
        )
    body = {
        k: v for k, v in attestation.items()
        if k not in ("signature", "authority_key_id")
    }
    if identity is not None:
        att_ident = body.get("identity")
        if (not isinstance(att_ident, dict)
                or any(att_ident.get(k) != identity.get(k) for k in IDENTITY_KEYS)):
            raise ContractValidationError(
                "UNVERIFIED_CLAIM_FORBIDDEN",
                "attestation identity does not match result identity",
            )
    if model_id is not None or body.get("model_id") is not None:
        if body.get("model_id") != model_id:
            raise ContractValidationError(
                "UNVERIFIED_CLAIM_FORBIDDEN",
                "attestation model does not match result model",
            )
    if service_id is not None or body.get("service_id") is not None:
        if body.get("service_id") != service_id:
            raise ContractValidationError(
                "UNVERIFIED_CLAIM_FORBIDDEN",
                "attestation channel does not match the execution channel",
            )
    if project_root is not None:
        try:
            att_project = os.path.normcase(
                str(Path(str(body.get("project_root"))).resolve()))
            want_project = os.path.normcase(str(Path(project_root).resolve()))
        except (OSError, ValueError):
            raise ContractValidationError(
                "UNVERIFIED_CLAIM_FORBIDDEN",
                "attestation project_root is invalid",
            )
        if att_project != want_project:
            raise ContractValidationError(
                "UNVERIFIED_CLAIM_FORBIDDEN",
                "attestation belongs to another project",
            )
    if approval_epoch is not None:
        if (not isinstance(body.get("approval_epoch"), str)
                or body["approval_epoch"] != approval_epoch):
            raise ContractValidationError(
                "UNVERIFIED_CLAIM_FORBIDDEN",
                "attestation approval epoch does not match this execution",
            )
    return verified


def validate_task_contract(
    task: dict[str, Any],
    *,
    strict_unknown_fields: bool = True,
) -> dict[str, Any]:
    """Validate and return a sanitized copy of an ``agenthub.agent-task/1`` contract."""
    if not isinstance(task, dict):
        raise ContractValidationError("INPUT_INVALID", "task contract must be a JSON object")
    if strict_unknown_fields:
        _check_unknown_fields(task, TASK_ALLOWED_FIELDS, "task")
    _check_required_fields(task, TASK_REQUIRED_FIELDS, "task")

    if task["schema"] != TASK_CONTRACT_SCHEMA or task["version"] != CONTRACT_VERSION:
        raise ContractValidationError(
            "SCHEMA_VERSION_UNSUPPORTED",
            f"expected {TASK_CONTRACT_SCHEMA}@{CONTRACT_VERSION}, got {task.get('schema')}@{task.get('version')}",
        )
    layer = str(task["layer"]).upper()
    if layer not in ORCHESTRATION_LAYERS:
        raise ContractValidationError("INPUT_INVALID", f"unsupported orchestration layer: {layer}")
    operation = str(task["operation"])
    if operation not in OPERATIONS:
        raise ContractValidationError("INVALID_OPERATION", f"unknown operation: {operation}")

    ident = _validate_identity(task["identity"], operation=operation, strict_unknown_fields=strict_unknown_fields)
    caller = _validate_caller(task["caller"], strict_unknown_fields=strict_unknown_fields)
    authority = _validate_authority(
        task["authority"],
        layer=layer,
        operation=operation,
        client_id=ident["client_id"],
        strict_unknown_fields=strict_unknown_fields,
    )
    target = _validate_target(
        task["target"],
        operation=operation,
        identity_client_id=ident["client_id"],
        strict_unknown_fields=strict_unknown_fields,
    )

    payload = task["payload"]
    if not isinstance(payload, dict):
        raise ContractValidationError("INPUT_INVALID", "payload must be an object")
    if operation in ("prepare", "start"):
        prompt = payload.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ContractValidationError("MISSING_REQUIRED_FIELD", "payload.prompt must be non-empty text")
        if not isinstance(payload.get("inputs"), list):
            raise ContractValidationError("INPUT_INVALID", "payload.inputs must be a list")
        if not isinstance(payload.get("expected_artifacts"), list):
            raise ContractValidationError("INPUT_INVALID", "payload.expected_artifacts must be a list")

    budget = task.get("budget")
    if budget is not None and not isinstance(budget, dict):
        raise ContractValidationError("INPUT_INVALID", "budget must be an object or null")
    timeout = task.get("timeout_seconds")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0):
        raise ContractValidationError("INPUT_INVALID", "timeout_seconds must be a positive integer")
    ext = task.get("ext")
    if ext is not None and not isinstance(ext, dict):
        raise ContractValidationError("INPUT_INVALID", "ext must be an object or null")

    return {
        "schema": TASK_CONTRACT_SCHEMA,
        "version": CONTRACT_VERSION,
        "layer": layer,
        "operation": operation,
        "identity": ident,
        "caller": caller,
        "authority": authority,
        "target": target,
        "payload": safe_data(copy.deepcopy(payload)),
        "budget": safe_data(copy.deepcopy(budget)) if budget is not None else {},
        "session_id": task.get("session_id"),
        "timeout_seconds": timeout,
        "ext": safe_data(copy.deepcopy(ext)) if ext is not None else {},
    }


def validate_result_contract(
    result: dict[str, Any],
    *,
    strict_unknown_fields: bool = True,
    attestation: Any = None,
    service_id: str | None = None,
    project_root: str | None = None,
    approval_epoch: str | None = None,
) -> dict[str, Any]:
    """Validate and return a sanitized copy of an ``agenthub.agent-result/1`` contract."""
    if not isinstance(result, dict):
        raise ContractValidationError("INPUT_INVALID", "result contract must be a JSON object")
    if strict_unknown_fields:
        _check_unknown_fields(result, RESULT_ALLOWED_FIELDS, "result")
    _check_required_fields(result, RESULT_REQUIRED_FIELDS, "result")

    if result["schema"] != RESULT_CONTRACT_SCHEMA or result["version"] != CONTRACT_VERSION:
        raise ContractValidationError(
            "SCHEMA_VERSION_UNSUPPORTED",
            f"expected {RESULT_CONTRACT_SCHEMA}@{CONTRACT_VERSION}, got {result.get('schema')}@{result.get('version')}",
        )
    layer = str(result["layer"]).upper()
    if layer not in ORCHESTRATION_LAYERS:
        raise ContractValidationError("INPUT_INVALID", f"unsupported orchestration layer: {layer}")
    operation = str(result["operation"])
    if operation not in OPERATIONS:
        raise ContractValidationError("INVALID_OPERATION", f"unknown operation: {operation}")
    status = str(result["status"]).upper()
    if status not in STATUSES:
        raise ContractValidationError("INVALID_STATUS", f"unknown status: {status}")
    reason_code = str(result["reason_code"])
    if reason_code not in REASON_CODES:
        raise ContractValidationError("INPUT_INVALID", f"unknown reason_code: {reason_code}")

    adapter_id = result["adapter_id"]
    if not isinstance(adapter_id, str) or not adapter_id.strip():
        raise ContractValidationError("INPUT_INVALID", "adapter_id must be a non-empty string")

    ident = _validate_identity(result["identity"], operation=operation, strict_unknown_fields=strict_unknown_fields)
    usage = _validate_usage(result["usage"], strict_unknown_fields=strict_unknown_fields)

    test_only = result.get("test_only", True)
    if type(test_only) is not bool:
        raise ContractValidationError("INPUT_INVALID", "test_only must be boolean")

    evidence = result.get("evidence") or []
    if not isinstance(evidence, list):
        raise ContractValidationError("INPUT_INVALID", "evidence must be a list")
    sanitized_evidence = safe_data(copy.deepcopy(evidence))

    verification = _validate_verification(
        result["verification"],
        test_only=test_only,
        evidence=sanitized_evidence,
        strict_unknown_fields=strict_unknown_fields,
        attestation=attestation,
        identity=ident,
        model_id=result.get("model_id"),
        service_id=service_id,
        project_root=project_root,
        approval_epoch=approval_epoch,
    )

    replay_allowed = result.get("replay_allowed", False)
    if type(replay_allowed) is not bool:
        raise ContractValidationError("INPUT_INVALID", "replay_allowed must be boolean")
    if status == "UNCERTAIN" and replay_allowed:
        raise ContractValidationError(
            "UNCERTAIN_REPLAY_FORBIDDEN",
            "UNCERTAIN result must never set replay_allowed=true",
        )
    if status in NO_REPLAY_STATUSES and replay_allowed:
        raise ContractValidationError(
            "NO_SAFE_REPLAY",
            f"status {status} forbids replay_allowed=true without a new attempt_id",
        )

    reconcile_required = result.get("reconcile_required", status == "UNCERTAIN")
    if type(reconcile_required) is not bool:
        raise ContractValidationError("INPUT_INVALID", "reconcile_required must be boolean")
    if status == "UNCERTAIN" and not reconcile_required:
        raise ContractValidationError(
            "UNCERTAIN_REPLAY_FORBIDDEN",
            "UNCERTAIN result must set reconcile_required=true",
        )

    next_attempt_required = result.get("next_attempt_required", status in NO_REPLAY_STATUSES and status != "RUNNING")
    if type(next_attempt_required) is not bool:
        raise ContractValidationError("INPUT_INVALID", "next_attempt_required must be boolean")

    detail = result.get("reason_detail")
    if detail is not None and not isinstance(detail, str):
        raise ContractValidationError("INPUT_INVALID", "reason_detail must be a string or null")
    budget = result.get("budget") or {}
    if not isinstance(budget, dict):
        raise ContractValidationError("INPUT_INVALID", "budget must be an object")
    data = result.get("data") or {}
    if not isinstance(data, dict):
        raise ContractValidationError("INPUT_INVALID", "data must be an object")
    ext = result.get("ext") or {}
    if not isinstance(ext, dict):
        raise ContractValidationError("INPUT_INVALID", "ext must be an object")

    return {
        "schema": RESULT_CONTRACT_SCHEMA,
        "version": CONTRACT_VERSION,
        "layer": layer,
        "operation": operation,
        "status": status,
        "reason_code": reason_code,
        "reason_detail": redact_text(detail) if detail else None,
        "identity": ident,
        "adapter_id": adapter_id.strip(),
        "client_version": result.get("client_version"),
        "model_id": result.get("model_id"),
        "session_id": result.get("session_id"),
        "replay_allowed": replay_allowed,
        "reconcile_required": reconcile_required,
        "next_attempt_required": next_attempt_required,
        "usage": usage,
        "verification": verification,
        "budget": safe_data(copy.deepcopy(budget)),
        "evidence": sanitized_evidence,
        "data": safe_data(copy.deepcopy(data)),
        "test_only": test_only,
        "ext": safe_data(copy.deepcopy(ext)),
    }


def make_result_contract(
    *,
    layer: str,
    operation: str,
    status: str,
    reason_code: str,
    identity: dict[str, Any],
    adapter_id: str,
    reason_detail: str | None = None,
    client_version: str | None = None,
    model_id: str | None = None,
    session_id: str | None = None,
    usage: dict[str, Any] | None = None,
    verification: dict[str, Any] | None = None,
    budget: dict[str, Any] | None = None,
    evidence: list[Any] | None = None,
    data: dict[str, Any] | None = None,
    test_only: bool = True,
    replay_allowed: bool = False,
    reconcile_required: bool | None = None,
    next_attempt_required: bool | None = None,
    ext: dict[str, Any] | None = None,
    attestation: Any = None,
    service_id: str | None = None,
    project_root: str | None = None,
    approval_epoch: str | None = None,
) -> dict[str, Any]:
    """Construct and validate an ``agenthub.agent-result/1`` document.

    ``attestation`` 必须是已经由 :func:`agenthub_orchestration.evidence.verify_execution_attestation`
    验签并绑定到本次身份/项目/epoch 的 body；否则所有 verified 断言被拒绝。
    """
    status_upper = str(status).upper()
    doc = {
        "schema": RESULT_CONTRACT_SCHEMA,
        "version": CONTRACT_VERSION,
        "layer": str(layer).upper(),
        "operation": operation,
        "status": status_upper,
        "reason_code": reason_code,
        "reason_detail": reason_detail,
        "identity": identity,
        "adapter_id": adapter_id,
        "client_version": client_version,
        "model_id": model_id,
        "session_id": session_id,
        "replay_allowed": replay_allowed,
        "reconcile_required": (status_upper == "UNCERTAIN") if reconcile_required is None else reconcile_required,
        "next_attempt_required": (
            (status_upper in NO_REPLAY_STATUSES and status_upper != "RUNNING")
            if next_attempt_required is None else next_attempt_required
        ),
        "usage": usage if usage is not None else unknown_usage(),
        "verification": verification if verification is not None else unverified_claim(test_only=test_only),
        "budget": budget or {},
        "evidence": evidence or [],
        "data": data or {},
        "test_only": test_only,
        "ext": ext or {},
    }
    return validate_result_contract(doc, attestation=attestation,
                                    service_id=service_id,
                                    project_root=project_root,
                                    approval_epoch=approval_epoch)


__all__ = [
    "AUTHORITY_ALLOWED_FIELDS",
    "CALLER_ROLES",
    "CONTRACT_VERSION",
    "ContractValidationError",
    "EVIDENCE_TIERS",
    "EXECUTION_TIERS",
    "MODEL_SELECTION_MODES",
    "OPERATIONS",
    "ORCHESTRATION_LAYERS",
    "ORCHESTRATION_REASONS",
    "REASON_CODES",
    "REDACTED",
    "RESULT_ALLOWED_FIELDS",
    "RESULT_CONTRACT_SCHEMA",
    "RESULT_REQUIRED_FIELDS",
    "STATUSES",
    "TASK_ALLOWED_FIELDS",
    "TASK_CONTRACT_SCHEMA",
    "TASK_REQUIRED_FIELDS",
    "UNKNOWN_FIELD_POLICY",
    "USAGE_STATES",
    "VERIFICATION_STATES",
    "make_result_contract",
    "unknown_usage",
    "unverified_claim",
    "validate_result_contract",
    "validate_task_contract",
]
