"""Single reason-code registry for AH-DURABLE-CORE-01.

TEST_ONLY.  Codes are stable strings; tests assert exact values and no code may
be silently converted into a success value.
"""
from __future__ import annotations

from typing import Any


class DurableCoreError(Exception):
    """Fail-closed error with a machine-readable reason code."""

    def __init__(self, code: str, message: str, **details: Any):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = dict(details)

    def as_dict(self) -> dict:
        return {
            "error": str(self),
            "code": self.code,
            "message": self.message,
            "details": dict(self.details),
        }


# --- validation / protocol -------------------------------------------------
INVALID_ARGUMENT = "INVALID_ARGUMENT"
CHALLENGE_UNKNOWN = "CHALLENGE_UNKNOWN"
CHALLENGE_REPLAYED = "CHALLENGE_REPLAYED"
CHALLENGE_EXPIRED = "CHALLENGE_EXPIRED"
CHALLENGE_PURPOSE_MISMATCH = "CHALLENGE_PURPOSE_MISMATCH"
CHALLENGE_SUBMISSION_BINDING_MISMATCH = "CHALLENGE_SUBMISSION_BINDING_MISMATCH"
CHALLENGE_CONSUMER_MISMATCH = "CHALLENGE_CONSUMER_MISMATCH"
CHALLENGE_CONSUME_RACE = "CHALLENGE_CONSUME_RACE"

# --- outbox ---------------------------------------------------------------
IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
EVENT_ID_CONFLICT = "EVENT_ID_CONFLICT"
OBSERVATION_UNKNOWN = "OBSERVATION_UNKNOWN"
ACK_NOT_OWNER = "ACK_NOT_OWNER"
ACK_ID_CONFLICT = "ACK_ID_CONFLICT"
ACCEPT_STATE_INCONSISTENT = "ACCEPT_STATE_INCONSISTENT"

# --- receipt --------------------------------------------------------------
RECEIPT_FINGERPRINT_CONFLICT = "RECEIPT_FINGERPRINT_CONFLICT"
ENVELOPE_REPLAY_ACROSS_CONSUMER = "ENVELOPE_REPLAY_ACROSS_CONSUMER"
RECEIPT_VERSION_ROLLBACK = "RECEIPT_VERSION_ROLLBACK"
RECEIPT_STATE_ROLLBACK = "RECEIPT_STATE_ROLLBACK"
RECEIPT_CAS_CONFLICT = "RECEIPT_CAS_CONFLICT"
RECEIPT_NOT_ACCEPTED = "RECEIPT_NOT_ACCEPTED"
TEST_ONLY_RECEIPT_REJECTED = "TEST_ONLY_RECEIPT_REJECTED"

# --- storage fail-closed ---------------------------------------------------
SQLITE_BUSY_FAIL_CLOSED = "SQLITE_BUSY_FAIL_CLOSED"
SQLITE_LOCKED_FAIL_CLOSED = "SQLITE_LOCKED_FAIL_CLOSED"
SQLITE_READONLY_FAIL_CLOSED = "SQLITE_READONLY_FAIL_CLOSED"
SQLITE_CORRUPT_FAIL_CLOSED = "SQLITE_CORRUPT_FAIL_CLOSED"
SQLITE_CANTOPEN_FAIL_CLOSED = "SQLITE_CANTOPEN_FAIL_CLOSED"
SQLITE_IOERR_FAIL_CLOSED = "SQLITE_IOERR_FAIL_CLOSED"
SQLITE_ERROR_FAIL_CLOSED = "SQLITE_ERROR_FAIL_CLOSED"
SQLITE_INIT_RACE_EXHAUSTED = "SQLITE_INIT_RACE_EXHAUSTED"
