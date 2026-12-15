"""Common result envelope for worker adapter operations.

The envelope is intentionally independent from the historic
``agenthub.adapter-result/1`` envelope.  It adds the eight lifecycle operations
required by TASK 28 while preserving the seven coordination identifiers.
Secrets are removed by key at every nesting level before serialization.
"""

from __future__ import annotations

import re

SCHEMA = "agenthub.worker-result/1"
OPERATIONS = (
    "doctor", "prepare", "start", "poll", "cancel", "reconcile",
    "collect_artifacts", "cleanup",
)
RESULT_FIELDS = (
    "schema", "operation", "status", "adapter_id", "client_id",
    "client_version", "model_id", "leader_task_id", "plan_id", "step_id",
    "run_id", "attempt_id", "session_id", "reason_code", "reason_detail",
    "budget", "evidence", "test_only", "production_eligible", "data",
)

_SENSITIVE_KEY = re.compile(
    r"(?i)(?:^|[_-])(token|passwd|password|pwd|secret|cookie|authorization|"
    r"auth|api[_-]?key|apikey|access[_-]?key|session[_-]?key|bearer|"
    r"credential|private[_-]?key)(?:$|[_-])"
)
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_OBVIOUS = re.compile(
    r"(?i)\b(?:sk|api|secret|token|gh[pousr]|xox[baprs])[-_][A-Za-z0-9_-]{16,}\b"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
    r"|\bAKIA[0-9A-Z]{16}\b"
)
REDACTED = "[REDACTED]"


def redact_text(value):
    if not isinstance(value, str):
        return value
    value = _BEARER.sub("Bearer " + REDACTED, value)
    return _OBVIOUS.sub(REDACTED, value)


def safe_data(value):
    """Recursively remove credential-shaped keys and values."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if not isinstance(key, str):
                continue
            if _SENSITIVE_KEY.search(key):
                continue
            result[key] = safe_data(item)
        return result
    if isinstance(value, (list, tuple)):
        return [safe_data(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def make_envelope(
    operation,
    status,
    adapter_id,
    client_id,
    *,
    client_version=None,
    model_id=None,
    leader_task_id=None,
    plan_id=None,
    step_id=None,
    run_id=None,
    attempt_id=None,
    session_id=None,
    reason_code=None,
    reason_detail=None,
    budget=None,
    evidence=None,
    data=None,
):
    if operation not in OPERATIONS:
        raise ValueError("unknown worker operation: %s" % operation)
    values = {
        "schema": SCHEMA,
        "operation": operation,
        "status": str(status).upper(),
        "adapter_id": adapter_id,
        "client_id": client_id,
        "client_version": client_version,
        "model_id": model_id,
        "leader_task_id": leader_task_id,
        "plan_id": plan_id,
        "step_id": step_id,
        "run_id": run_id,
        "attempt_id": attempt_id,
        "session_id": session_id,
        "reason_code": reason_code,
        "reason_detail": redact_text(reason_detail) if reason_detail else None,
        "budget": safe_data(budget or {}),
        "evidence": safe_data(evidence or []),
        "test_only": True,
        "production_eligible": False,
        "data": safe_data(data or {}),
    }
    return {name: values[name] for name in RESULT_FIELDS}
