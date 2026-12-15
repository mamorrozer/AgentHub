"""Stable status and reason vocabulary for the TASK 28 worker contract.

No adapter emits ``SUCCESS``, ``COMPLETED`` or ``ACCEPTED``.  ``RESULT_READY``
means the declared artifacts were physically read and verified; it is not a
business acceptance and never upgrades ADAPTER / TEST_ONLY evidence to a real
client verdict.
"""

STATUSES = (
    "NEW",
    "PREPARED",
    "RUNNING",
    "RESULT_READY",
    "FAILED",
    "REJECTED",
    "CANCELLED",
    "TIMEOUT",
    "UNCERTAIN",
    "BLOCKED",
    "MANUAL_REQUIRED",
    "CLEANED",
)

# The public UNKNOWN outcome is represented by UNCERTAIN so it cannot be
# confused with a client-reported terminal result.  Every UNKNOWN path carries
# reason_code UNKNOWN_REQUIRES_RECONCILE and replay_allowed=false.
UNKNOWN_STATUS = "UNCERTAIN"

# States in which a second start is forbidden without a new attempt_id.
NO_REPLAY_STATUSES = frozenset({
    "RUNNING", "RESULT_READY", "FAILED", "REJECTED", "CANCELLED",
    "TIMEOUT", "UNCERTAIN",
})

# States where cleanup may be requested (evidence is retained).
CLEANABLE_STATUSES = frozenset({
    "RESULT_READY", "FAILED", "REJECTED", "CANCELLED", "TIMEOUT",
    "UNCERTAIN", "BLOCKED", "MANUAL_REQUIRED", "CLEANED",
})

REASONS = (
    "OK",
    "IDEMPOTENT_REPLAY",
    "DUPLICATE_REQUEST",
    "INPUT_INVALID",
    "SENSITIVE_INPUT_REFUSED",
    "INPUT_HASH_MISMATCH",
    "BUDGET_EXHAUSTED",
    "BUDGET_RECORDED",
    "LAUNCH_BROKER_UNAVAILABLE",
    "LAUNCH_BROKER_REFUSED",
    "HOST_FACT_UNVERIFIED",
    "CLIENT_NOT_AVAILABLE",
    "BINARY_PIN_MISMATCH",
    "PREFLIGHT_NOT_APPROVED",
    "CLIENT_UNVERIFIED",
    "PROCESS_NOT_STARTED",
    "PROCESS_EXITED_NONZERO",
    "INVALID_JSON",
    "INVALID_EVENT",
    "UNEXPECTED_TOOL_EVENT",
    "CLIENT_ERROR_EVENT",
    "SESSION_MISSING",
    "SESSION_MISMATCH",
    "NO_TERMINAL_EVENT",
    "MODEL_MISMATCH",
    "CLIENT_RESULT_TASK_MISMATCH",
    "TIMEOUT",
    "DISCONNECTED",
    "CANCELLED",
    "ARTIFACT_MISSING",
    "ARTIFACT_HASH_MISMATCH",
    "ARTIFACT_SCHEMA_INVALID",
    "ARTIFACT_UNSAFE_PATH",
    "NO_SAFE_REPLAY",
    "UNKNOWN_REQUIRES_RECONCILE",
    "NOT_TERMINAL",
    "ACP_INITIALIZE_UNPROVEN",
    "OFFICIAL_API_NO_TERMINAL_EVENT",
    "CODEX_DISABLED",
    "MANUAL_ONLY",
    "MANUAL_RECEIPT_REQUIRED",
    "CLEANUP_REFUSED_NOT_TERMINAL",
    "CLEANED",
)

# Reason codes that can only mean "no client success is established".
NON_SUCCESS_REASONS = frozenset({
    "LAUNCH_BROKER_UNAVAILABLE", "LAUNCH_BROKER_REFUSED", "HOST_FACT_UNVERIFIED",
    "PROCESS_NOT_STARTED", "PROCESS_EXITED_NONZERO", "INVALID_JSON",
    "INVALID_EVENT", "NO_TERMINAL_EVENT", "TIMEOUT", "DISCONNECTED",
    "ARTIFACT_MISSING", "ARTIFACT_HASH_MISMATCH", "ARTIFACT_SCHEMA_INVALID",
    "ARTIFACT_UNSAFE_PATH", "NO_SAFE_REPLAY", "UNKNOWN_REQUIRES_RECONCILE",
    "ACP_INITIALIZE_UNPROVEN", "OFFICIAL_API_NO_TERMINAL_EVENT",
    "CODEX_DISABLED",
})
