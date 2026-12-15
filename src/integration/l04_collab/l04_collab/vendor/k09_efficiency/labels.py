"""Evidence labels shared by every K09 output.

The whole point of K09 is that the numbers are not blended.  A consumer must be
able to tell, field by field, whether a value was measured, simulated, derived
from characters, estimated from a verified price, or simply unknown.
"""
from __future__ import annotations

UNKNOWN = "UNKNOWN"
NOT_MEASURED = "NOT_MEASURED"
MEASURED = "MEASURED"
HISTORICAL_RECOMPUTE = "HISTORICAL_RECOMPUTE"
SIMULATED = "SIMULATED"
PREDICTED_NOT_MEASURED = "PREDICTED_NOT_MEASURED"
REAL_TOKENS = "REAL_TOKENS"
PARTIAL_REAL_TOKENS = "PARTIAL_REAL_TOKENS"
CHARS_PROXY = "CHARS_PROXY_NOT_TOKENS"
BYTES_PROXY = "BYTES_PROXY_NOT_TOKENS"
ESTIMATED = "ESTIMATED"
ESTIMATED_PARTIAL = "ESTIMATED_PARTIAL"
TIER_ONLY = "COST_TIER_ONLY_NOT_PRICE"
ACTUAL_BILL = "ACTUAL_BILL"
NO_ACTUAL_BILL = "NO_ACTUAL_BILL_IMPORTED"
CONFIGURED = "CONFIGURED"
PROBED = "PROBED"
VERIFIED = "VERIFIED"
UNVERIFIED = "UNVERIFIED"

SUCCESS_STATUSES = {"RESULT_READY", "COMPLETED", "CLEANED"}
FAILURE_STATUSES = {"FAILED", "TIMEOUT", "CANCELLED", "BLOCKED",
                    "BLOCKED_BY_DEP", "DENIED", "ERROR"}
UNKNOWN_STATUSES = {None, "", "UNKNOWN", "PENDING", "RUNNING", "PREPARED"}


def is_success(status) -> bool:
    return str(status or "").upper() in SUCCESS_STATUSES


def is_failure(status) -> bool:
    return str(status or "").upper() in FAILURE_STATUSES


def is_unknown_outcome(status) -> bool:
    return status in UNKNOWN_STATUSES


def status_of(value, *, measured_label=MEASURED) -> str:
    """Return UNKNOWN when a value is absent; never coerce it to zero."""
    return measured_label if value is not None else UNKNOWN


def merge_unknown_status(known: int, unknown: int, *, measured=MEASURED,
                         partial=ESTIMATED_PARTIAL) -> str:
    """MEASURED only when every sample is known."""
    if known <= 0:
        return UNKNOWN
    if unknown > 0:
        return partial
    return measured
