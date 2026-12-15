"""Minimal, explicit lifecycle state machine aligned with the 8-op worker contract.

Enforces fail-closed transition guards:
- ``UNCERTAIN`` can never be replayed via ``start`` (only ``reconcile`` or ``cleanup``).
- ``RUNNING`` cannot be cleaned up directly (``CLEANUP_REFUSED_NOT_TERMINAL``).
- Terminal attempts cannot restart without a new ``attempt_id``.
"""

from __future__ import annotations

from agenthub_workers.contract import OPERATIONS
from agenthub_workers.status import CLEANABLE_STATUSES, NO_REPLAY_STATUSES, STATUSES

from .contracts import ContractValidationError

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "NEW": frozenset({"PREPARED", "BLOCKED", "REJECTED", "MANUAL_REQUIRED"}),
    "PREPARED": frozenset({"RUNNING", "CANCELLED", "BLOCKED", "FAILED", "UNCERTAIN", "CLEANED"}),
    "RUNNING": frozenset({"RESULT_READY", "FAILED", "REJECTED", "CANCELLED", "TIMEOUT", "UNCERTAIN"}),
    "UNCERTAIN": frozenset({
        "RUNNING", "RESULT_READY", "FAILED", "REJECTED",
        "CANCELLED", "TIMEOUT", "UNCERTAIN", "CLEANED",
    }),
    "RESULT_READY": frozenset({"CLEANED"}),
    "FAILED": frozenset({"CLEANED"}),
    "REJECTED": frozenset({"CLEANED"}),
    "CANCELLED": frozenset({"CLEANED"}),
    "TIMEOUT": frozenset({"CLEANED"}),
    "BLOCKED": frozenset({"CLEANED"}),
    "MANUAL_REQUIRED": frozenset({"CLEANED"}),
    "CLEANED": frozenset(),
}

OPERATION_ALLOWED_TARGETS: dict[str, frozenset[str]] = {
    "doctor": frozenset({"BLOCKED", "MANUAL_REQUIRED"}),
    "prepare": frozenset({"PREPARED", "BLOCKED", "REJECTED", "MANUAL_REQUIRED"}),
    "start": frozenset({"RUNNING", "BLOCKED", "FAILED", "REJECTED", "UNCERTAIN"}),
    "poll": frozenset({"RUNNING", "RESULT_READY", "FAILED", "REJECTED", "CANCELLED", "TIMEOUT", "UNCERTAIN"}),
    "cancel": frozenset({"CANCELLED", "UNCERTAIN", "BLOCKED"}),
    "reconcile": frozenset({
        "RUNNING", "RESULT_READY", "FAILED", "REJECTED",
        "CANCELLED", "TIMEOUT", "UNCERTAIN", "BLOCKED",
    }),
    "collect_artifacts": frozenset({"PREPARED", "RESULT_READY", "REJECTED", "BLOCKED"}),
    "cleanup": frozenset({"CLEANED", "BLOCKED", "UNCERTAIN"}),
}


def can_replay(status: str) -> bool:
    """Return True only if an attempt in ``status`` could safely be started."""
    normalized = str(status or "").upper()
    if normalized not in STATUSES:
        return False
    return normalized not in NO_REPLAY_STATUSES and normalized == "PREPARED"


def validate_transition(current_status: str, next_status: str, *, operation: str) -> None:
    """Validate a lifecycle transition for a given worker operation."""
    if operation not in OPERATIONS:
        raise ContractValidationError("INVALID_OPERATION", f"unknown lifecycle operation: {operation}")
    cur = str(current_status or "").upper()
    nxt = str(next_status or "").upper()
    if cur not in STATUSES:
        raise ContractValidationError("INVALID_STATUS", f"unknown current status: {cur}")
    if nxt not in STATUSES:
        raise ContractValidationError("INVALID_STATUS", f"unknown next status: {nxt}")

    # Explicit fail-closed guard: UNCERTAIN cannot be started/replayed.
    if cur == "UNCERTAIN" and operation == "start":
        raise ContractValidationError(
            "UNCERTAIN_REPLAY_FORBIDDEN",
            "cannot start/replay an attempt in UNCERTAIN state; explicit reconcile is required",
        )

    # Explicit guard: NO_REPLAY_STATUSES cannot transition to RUNNING via start.
    if cur in NO_REPLAY_STATUSES and operation == "start":
        raise ContractValidationError(
            "NO_SAFE_REPLAY",
            f"cannot start attempt from {cur}; allocate a new attempt_id",
        )

    # Explicit guard: cleanup refused while RUNNING or non-cleanable.
    if operation == "cleanup" and nxt == "CLEANED":
        if cur == "RUNNING" or cur not in (CLEANABLE_STATUSES | {"PREPARED"}):
            raise ContractValidationError(
                "CLEANUP_REFUSED_NOT_TERMINAL",
                f"cannot cleanup attempt in non-terminal state {cur}",
            )

    if nxt not in OPERATION_ALLOWED_TARGETS[operation]:
        raise ContractValidationError(
            "INVALID_STATE_TRANSITION",
            f"operation {operation} cannot emit target status {nxt}",
        )

    # Idempotent self-reads on poll/reconcile/collect_artifacts are allowed where consistent.
    if cur == nxt and operation in ("poll", "reconcile", "collect_artifacts", "cleanup"):
        return

    if nxt not in ALLOWED_TRANSITIONS[cur]:
        raise ContractValidationError(
            "INVALID_STATE_TRANSITION",
            f"transition {cur} -> {nxt} is not permitted for operation {operation}",
        )


__all__ = [
    "ALLOWED_TRANSITIONS",
    "OPERATION_ALLOWED_TARGETS",
    "can_replay",
    "validate_transition",
]
