"""Module A: PersistentChallengeStore (TEST_ONLY / MOCK_PASS).

Purpose and submission binding are always checked at consumption.  The
consumer ID is required at consumption and enforced against an issue-time
binding when one exists; ``BoundChallengeStoreAdapter`` binds the consumer at
issue time from authoritative state, which is the full three-binding
integration path.  Consumption is a single ``UPDATE ... WHERE state='ISSUED'``
inside one IMMEDIATE transaction; the row count must be exactly one.  A lost
connection after COMMIT still leaves the row CONSUMED on disk.  Any database
failure raises a fail-closed DurableCoreError.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Any, Callable

from .common import call_crash_hook, now_ms, require_nonempty, validate_ttl
from .database import Database
from .errors import (
    CHALLENGE_CONSUMER_MISMATCH,
    CHALLENGE_CONSUME_RACE,
    CHALLENGE_EXPIRED,
    CHALLENGE_PURPOSE_MISMATCH,
    CHALLENGE_REPLAYED,
    CHALLENGE_SUBMISSION_BINDING_MISMATCH,
    CHALLENGE_UNKNOWN,
    DurableCoreError,
)


@dataclass(frozen=True)
class ChallengeRecord:
    challenge: str
    purpose: str
    submission_binding: str
    allowed_consumer: str | None
    consumer_id: str | None
    state: str
    issued_at_ms: int
    expires_at_ms: int
    consumed_at_ms: int | None = None

    def is_expired(self, at_ms: int | None = None) -> bool:
        at = now_ms() if at_ms is None else at_ms
        return self.expires_at_ms <= at

    def as_dict(self) -> dict:
        return {
            "challenge": self.challenge, "purpose": self.purpose,
            "submission_binding": self.submission_binding,
            "allowed_consumer": self.allowed_consumer, "consumer_id": self.consumer_id,
            "state": self.state, "issued_at_ms": self.issued_at_ms,
            "expires_at_ms": self.expires_at_ms, "consumed_at_ms": self.consumed_at_ms,
        }


def _from_row(row: Any) -> ChallengeRecord:
    return ChallengeRecord(
        challenge=row["challenge"], purpose=row["purpose"],
        submission_binding=row["submission_binding"],
        allowed_consumer=row["allowed_consumer"], consumer_id=row["consumer_id"],
        state=row["state"], issued_at_ms=row["issued_at_ms"],
        expires_at_ms=row["expires_at_ms"], consumed_at_ms=row["consumed_at_ms"],
    )


class PersistentChallengeStore:
    """SQLite-backed, single-winner, restart-safe challenge store."""

    def __init__(self, db: Database):
        self.db = db

    def issue(self, *, purpose: str, submission_binding: str, ttl_seconds: int = 300,
              consumer_id: str | None = None, at_ms: int | None = None,
              crash_hook: Callable[[str], None] | None = None) -> ChallengeRecord:
        purpose = require_nonempty(purpose, "purpose")
        binding = require_nonempty(submission_binding, "submission_binding")
        ttl = validate_ttl(ttl_seconds)
        if consumer_id is not None:
            consumer_id = require_nonempty(consumer_id, "consumer_id")
        issued = now_ms() if at_ms is None else int(at_ms)
        value = secrets.token_urlsafe(32)  # 256 bits of OS CSPRNG entropy
        record = ChallengeRecord(value, purpose, binding, consumer_id, None,
                                 "ISSUED", issued, issued + ttl * 1000, None)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO durable_challenges(challenge, purpose, submission_binding, "
                "allowed_consumer, consumer_id, state, issued_at_ms, expires_at_ms, consumed_at_ms) "
                "VALUES (?,?,?,?,?,?,?,?,NULL)",
                (value, purpose, binding, consumer_id, None, "ISSUED", issued, record.expires_at_ms),
            )
            call_crash_hook(crash_hook, "BEFORE_COMMIT")
        call_crash_hook(crash_hook, "AFTER_COMMIT_BEFORE_RETURN")
        return record

    def lookup(self, challenge: str) -> ChallengeRecord | None:
        require_nonempty(challenge, "challenge")
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM durable_challenges WHERE challenge=?", (challenge,)).fetchone()
        return _from_row(row) if row is not None else None

    def is_consumed(self, challenge: str) -> bool:
        record = self.lookup(challenge)
        if record is None:
            raise DurableCoreError(CHALLENGE_UNKNOWN, "challenge not issued")
        return record.state == "CONSUMED"

    def consume(self, challenge: str, *, purpose: str, submission_binding: str,
                consumer_id: str, at_ms: int | None = None,
                crash_hook: Callable[[str], None] | None = None) -> ChallengeRecord:
        """Atomically consume one bound challenge.  No unbound shortcut exists."""
        require_nonempty(challenge, "challenge")
        purpose = require_nonempty(purpose, "purpose")
        binding = require_nonempty(submission_binding, "submission_binding")
        consumer_id = require_nonempty(consumer_id, "consumer_id")
        at = now_ms() if at_ms is None else int(at_ms)
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM durable_challenges WHERE challenge=?", (challenge,)).fetchone()
            if row is None:
                raise DurableCoreError(CHALLENGE_UNKNOWN, "challenge not issued")
            record = _from_row(row)
            if record.state == "CONSUMED":
                raise DurableCoreError(CHALLENGE_REPLAYED, "challenge already consumed")
            if record.expires_at_ms <= at:
                raise DurableCoreError(CHALLENGE_EXPIRED, "challenge expired")
            if record.purpose != purpose:
                raise DurableCoreError(CHALLENGE_PURPOSE_MISMATCH, "purpose mismatch")
            if record.submission_binding != binding:
                raise DurableCoreError(CHALLENGE_SUBMISSION_BINDING_MISMATCH,
                                       "submission binding mismatch")
            if record.allowed_consumer is not None and record.allowed_consumer != consumer_id:
                raise DurableCoreError(CHALLENGE_CONSUMER_MISMATCH, "consumer mismatch")
            cur = conn.execute(
                "UPDATE durable_challenges SET state='CONSUMED', consumer_id=?, consumed_at_ms=? "
                "WHERE challenge=? AND state='ISSUED' AND expires_at_ms>?",
                (consumer_id, at, challenge, at),
            )
            if cur.rowcount != 1:
                raise DurableCoreError(CHALLENGE_CONSUME_RACE, "single-winner CAS failed")
            consumed = ChallengeRecord(
                challenge, record.purpose, record.submission_binding,
                record.allowed_consumer, consumer_id, "CONSUMED",
                record.issued_at_ms, record.expires_at_ms, at,
            )
            call_crash_hook(crash_hook, "BEFORE_COMMIT")
        call_crash_hook(crash_hook, "AFTER_COMMIT_BEFORE_RETURN")
        return consumed
