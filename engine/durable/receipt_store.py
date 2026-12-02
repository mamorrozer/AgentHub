"""Module C: AcceptanceReceiptStore prototype (TEST_ONLY / MOCK_PASS).

A receipt is bound to envelope/attestation/fact hashes, one consumer, one
plan/step and a monotonic envelope version.  Duplicate submission returns the
original row; cross-consumer replay, old versions and state rollback are
rejected.  TEST_ONLY receipts can never satisfy a production dependency --
there is no production-accept implementation in this module.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .common import (
    canonical_hash, call_crash_hook, now_ms, require_bool,
    require_nonempty, require_positive_int,
)
from .database import Database
from .errors import (
    ENVELOPE_REPLAY_ACROSS_CONSUMER,
    INVALID_ARGUMENT,
    OBSERVATION_UNKNOWN,
    RECEIPT_CAS_CONFLICT,
    RECEIPT_FINGERPRINT_CONFLICT,
    RECEIPT_NOT_ACCEPTED,
    RECEIPT_STATE_ROLLBACK,
    RECEIPT_VERSION_ROLLBACK,
    TEST_ONLY_RECEIPT_REJECTED,
    DurableCoreError,
)

ALLOWED_STATES = ("ISSUED", "PROJECTED", "ACCEPTED", "REVOKED")
_STATE_RANK = {name: index for index, name in enumerate(ALLOWED_STATES)}


@dataclass(frozen=True)
class ReceiptRecord:
    receipt_id: str
    consumer_id: str
    envelope_sha256: str
    attestation_sha256: str
    fact_sha256: str
    plan_id: str
    step_id: str
    envelope_version: int
    state: str
    state_version: int
    test_only: bool
    created_at_ms: int
    updated_at_ms: int

    def as_dict(self) -> dict:
        return {
            "receipt_id": self.receipt_id, "consumer_id": self.consumer_id,
            "envelope_sha256": self.envelope_sha256,
            "attestation_sha256": self.attestation_sha256,
            "fact_sha256": self.fact_sha256, "plan_id": self.plan_id,
            "step_id": self.step_id, "envelope_version": self.envelope_version,
            "state": self.state, "state_version": self.state_version,
            "test_only": self.test_only, "created_at_ms": self.created_at_ms,
            "updated_at_ms": self.updated_at_ms,
        }


def _from_row(row: Any) -> ReceiptRecord:
    return ReceiptRecord(
        receipt_id=row["receipt_id"], consumer_id=row["consumer_id"],
        envelope_sha256=row["envelope_sha256"],
        attestation_sha256=row["attestation_sha256"],
        fact_sha256=row["fact_sha256"], plan_id=row["plan_id"],
        step_id=row["step_id"], envelope_version=row["envelope_version"],
        state=row["state"], state_version=row["state_version"],
        test_only=bool(row["test_only"]), created_at_ms=row["created_at_ms"],
        updated_at_ms=row["updated_at_ms"],
    )


class AcceptanceReceiptStore:
    """Prototype receipt ledger.  No production dependency can be satisfied."""

    def __init__(self, db: Database):
        self.db = db

    def issue(self, *, receipt_id: str, consumer_id: str, envelope: Any,
              attestation: Any, fact: Any, plan_id: str, step_id: str,
              envelope_version: int, state: str, test_only: bool,
              at_ms: int | None = None,
              crash_hook: Callable[[str], None] | None = None) -> tuple[ReceiptRecord, bool]:
        receipt_id = require_nonempty(receipt_id, "receipt_id")
        consumer_id = require_nonempty(consumer_id, "consumer_id")
        plan_id = require_nonempty(plan_id, "plan_id")
        step_id = require_nonempty(step_id, "step_id")
        version = require_positive_int(envelope_version, "envelope_version")
        test_only = require_bool(test_only, "test_only")
        if state not in ALLOWED_STATES:
            raise DurableCoreError(INVALID_ARGUMENT, "unknown receipt state")
        hashes = {
            "envelope_sha256": canonical_hash(envelope),
            "attestation_sha256": canonical_hash(attestation),
            "fact_sha256": canonical_hash(fact),
        }
        at = now_ms() if at_ms is None else int(at_ms)
        duplicate = False
        with self.db.transaction() as conn:
            by_id = conn.execute(
                "SELECT * FROM durable_receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
            by_envelope = conn.execute(
                "SELECT * FROM durable_receipts WHERE envelope_sha256=?",
                (hashes["envelope_sha256"],)).fetchall()
            foreign = [r for r in by_envelope if r["consumer_id"] != consumer_id]
            if foreign:
                raise DurableCoreError(ENVELOPE_REPLAY_ACROSS_CONSUMER,
                                       "envelope already bound to a different consumer")

            if by_id is not None:
                existing = _from_row(by_id)
                self._require_same(existing, consumer_id, hashes, plan_id, step_id, version,
                                   state, test_only)
                record, duplicate = existing, True
            else:
                same_pair = [r for r in by_envelope
                             if r["consumer_id"] == consumer_id
                             and r["plan_id"] == plan_id and r["step_id"] == step_id]
                high = conn.execute(
                    "SELECT * FROM durable_receipt_highwater WHERE plan_id=? AND step_id=? "
                    "AND consumer_id=?", (plan_id, step_id, consumer_id)).fetchone()
                if high is not None:
                    if version < high["high_version"]:
                        raise DurableCoreError(RECEIPT_VERSION_ROLLBACK,
                                               "envelope version is older than the high-water mark")
                    if version == high["high_version"] and \
                            high["envelope_sha256"] != hashes["envelope_sha256"]:
                        raise DurableCoreError(RECEIPT_FINGERPRINT_CONFLICT,
                                               "same version with a different envelope")
                if same_pair:
                    original = _from_row(same_pair[0])
                    self._require_same(original, consumer_id, hashes, plan_id, step_id,
                                       version, state, test_only)
                    record, duplicate = original, True
                else:
                    conn.execute(
                        "INSERT INTO durable_receipts(receipt_id, consumer_id, envelope_sha256, "
                        "attestation_sha256, fact_sha256, plan_id, step_id, envelope_version, "
                        "state, state_version, test_only, created_at_ms, updated_at_ms) "
                        "VALUES (?,?,?,?,?,?,?,?,?,1,?,?,?)",
                        (receipt_id, consumer_id, hashes["envelope_sha256"],
                         hashes["attestation_sha256"], hashes["fact_sha256"],
                         plan_id, step_id, version, state, int(test_only), at, at),
                    )
                    conn.execute(
                        "INSERT INTO durable_receipt_highwater(plan_id, step_id, consumer_id, "
                        "high_version, envelope_sha256) VALUES (?,?,?,?,?) "
                        "ON CONFLICT(plan_id, step_id, consumer_id) DO UPDATE SET "
                        "high_version=excluded.high_version, "
                        "envelope_sha256=excluded.envelope_sha256",
                        (plan_id, step_id, consumer_id, version, hashes["envelope_sha256"]),
                    )
                    row = conn.execute(
                        "SELECT * FROM durable_receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
                    record = _from_row(row)
            call_crash_hook(crash_hook, "BEFORE_COMMIT")
        call_crash_hook(crash_hook, "AFTER_COMMIT_BEFORE_RETURN")
        return record, duplicate

    @staticmethod
    def _require_same(existing: ReceiptRecord, consumer_id: str, hashes: dict,
                      plan_id: str, step_id: str, version: int, state: str,
                      test_only: bool) -> None:
        if existing.consumer_id != consumer_id:
            raise DurableCoreError(ENVELOPE_REPLAY_ACROSS_CONSUMER,
                                   "receipt already bound to a different consumer")
        for field in ("envelope_sha256", "attestation_sha256", "fact_sha256"):
            if getattr(existing, field) != hashes[field]:
                raise DurableCoreError(RECEIPT_FINGERPRINT_CONFLICT,
                                       f"{field} differs from stored receipt")
        if existing.plan_id != plan_id or existing.step_id != step_id:
            raise DurableCoreError(RECEIPT_FINGERPRINT_CONFLICT, "plan/step binding differs")
        if version < existing.envelope_version:
            raise DurableCoreError(RECEIPT_VERSION_ROLLBACK, "old envelope version")
        if version > existing.envelope_version:
            raise DurableCoreError(RECEIPT_CAS_CONFLICT, "newer envelope version via issue")
        if existing.state != state or existing.test_only != test_only:
            raise DurableCoreError(RECEIPT_FINGERPRINT_CONFLICT,
                                   "state or test_only differs from stored receipt")

    def get(self, receipt_id: str) -> ReceiptRecord:
        require_nonempty(receipt_id, "receipt_id")
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM durable_receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
        if row is None:
            raise DurableCoreError(OBSERVATION_UNKNOWN, "receipt not found")
        return _from_row(row)

    def transition(self, receipt_id: str, *, new_state: str, expected_state: str,
                   expected_version: int, at_ms: int | None = None) -> ReceiptRecord:
        """Compare-and-swap state update.  No blind overwrite is possible."""
        if new_state not in ALLOWED_STATES or expected_state not in ALLOWED_STATES:
            raise DurableCoreError(INVALID_ARGUMENT, "unknown receipt state")
        at = now_ms() if at_ms is None else int(at_ms)
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM durable_receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
            if row is None:
                raise DurableCoreError(OBSERVATION_UNKNOWN, "receipt not found")
            current = _from_row(row)
            if current.state != expected_state or current.state_version != expected_version:
                raise DurableCoreError(RECEIPT_CAS_CONFLICT,
                                       "expected state or version does not match")
            if _STATE_RANK[new_state] < _STATE_RANK[expected_state]:
                raise DurableCoreError(RECEIPT_STATE_ROLLBACK, "state rollback rejected")
            if new_state == expected_state:
                raise DurableCoreError(RECEIPT_CAS_CONFLICT, "no state change requested")
            conn.execute(
                "UPDATE durable_receipts SET state=?, state_version=state_version+1, "
                "updated_at_ms=? WHERE receipt_id=? AND state=? AND state_version=?",
                (new_state, at, receipt_id, expected_state, expected_version),
            )
            fresh = conn.execute(
                "SELECT * FROM durable_receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
        return _from_row(fresh)

    def require_production_dependency(self, receipt_id: str) -> ReceiptRecord:
        """Only guard; never grants acceptance.  TEST_ONLY always fails."""
        record = self.get(receipt_id)
        if record.test_only:
            raise DurableCoreError(TEST_ONLY_RECEIPT_REJECTED,
                                   "TEST_ONLY receipt cannot satisfy a production dependency")
        if record.state != "ACCEPTED":
            raise DurableCoreError(RECEIPT_NOT_ACCEPTED, "receipt is not ACCEPTED")
        return record
