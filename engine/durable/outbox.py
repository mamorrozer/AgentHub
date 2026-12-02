"""Module B: DurableObservationOutbox (TEST_ONLY / MOCK_PASS).

The business-state write and the observation-event insert share ONE SQLite
transaction on ONE database file.  This is deliberately NOT a cross-database
single transaction.  Consumers claim rows with a lease, acknowledge with an
idempotent ACK, and reconciliation re-delivers PENDING/expired-IN_FLIGHT rows.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .common import canonical_hash, call_crash_hook, json_dump, json_load, now_ms, require_nonempty
from .database import Database
from .errors import (
    ACCEPT_STATE_INCONSISTENT,
    ACK_ID_CONFLICT,
    ACK_NOT_OWNER,
    DurableCoreError,
    EVENT_ID_CONFLICT,
    IDEMPOTENCY_CONFLICT,
    OBSERVATION_UNKNOWN,
)


@dataclass(frozen=True)
class OutboxRecord:
    observation_id: str
    idempotency_key: str
    event_id: str
    business_state_key: str
    payload_json: str
    payload_sha256: str
    state: str
    attempts: int
    lease_owner: str | None
    lease_until_ms: int | None
    last_error: str | None
    created_at_ms: int
    acked_at_ms: int | None

    @property
    def payload(self) -> Any:
        return json_load(self.payload_json)

    def as_dict(self) -> dict:
        return {
            "observation_id": self.observation_id, "idempotency_key": self.idempotency_key,
            "event_id": self.event_id, "business_state_key": self.business_state_key,
            "payload_json": self.payload_json, "payload_sha256": self.payload_sha256,
            "state": self.state, "attempts": self.attempts,
            "lease_owner": self.lease_owner, "lease_until_ms": self.lease_until_ms,
            "last_error": self.last_error, "created_at_ms": self.created_at_ms,
            "acked_at_ms": self.acked_at_ms,
        }


def _from_row(row: Any) -> OutboxRecord:
    return OutboxRecord(
        observation_id=row["observation_id"], idempotency_key=row["idempotency_key"],
        event_id=row["event_id"], business_state_key=row["business_state_key"],
        payload_json=row["payload_json"], payload_sha256=row["payload_sha256"],
        state=row["state"], attempts=row["attempts"], lease_owner=row["lease_owner"],
        lease_until_ms=row["lease_until_ms"], last_error=row["last_error"],
        created_at_ms=row["created_at_ms"], acked_at_ms=row["acked_at_ms"],
    )


class DurableObservationOutbox:
    """Atomic business-state + observation commit, with reconciliation."""

    def __init__(self, db: Database):
        self.db = db

    def commit_business_and_outbox(
        self, *, business_state_key: str, business_state: Any, event_id: str,
        idempotency_key: str, payload: Any, at_ms: int | None = None,
        crash_hook: Callable[[str], None] | None = None,
    ) -> tuple[OutboxRecord, bool]:
        """Return ``(record, duplicate)``; duplicate replays return the original row.

        ``crash_hook('BEFORE_COMMIT')`` fires inside the transaction;
        ``crash_hook('AFTER_COMMIT_BEFORE_RETURN')`` fires after COMMIT, which
        simulates a committed-but-not-returned caller crash.
        """
        key = require_nonempty(business_state_key, "business_state_key")
        event_id = require_nonempty(event_id, "event_id")
        idem = require_nonempty(idempotency_key, "idempotency_key")
        payload_sha = canonical_hash(payload)
        state_sha = canonical_hash(business_state)
        payload_text = json_dump(payload)
        state_text = json_dump(business_state)
        at = now_ms() if at_ms is None else int(at_ms)
        duplicate = False
        with self.db.transaction() as conn:
            by_key = conn.execute(
                "SELECT * FROM durable_outbox WHERE idempotency_key=?", (idem,)).fetchone()
            by_event = conn.execute(
                "SELECT * FROM durable_outbox WHERE event_id=?", (event_id,)).fetchone()
            if by_key is not None or by_event is not None:
                if by_key is not None and by_key["event_id"] != event_id:
                    raise DurableCoreError(EVENT_ID_CONFLICT,
                                           "idempotency key already bound to another event id")
                if by_key is not None and by_event is not None and \
                        by_key["observation_id"] != by_event["observation_id"]:
                    raise DurableCoreError(EVENT_ID_CONFLICT,
                                           "idempotency key and event id belong to different rows")
                existing = by_key if by_key is not None else by_event
                if (existing["event_id"] == event_id and existing["idempotency_key"] == idem
                        and existing["business_state_key"] == key
                        and existing["payload_sha256"] == payload_sha):
                    duplicate = True
                    record = _from_row(existing)
                else:
                    raise DurableCoreError(IDEMPOTENCY_CONFLICT,
                                           "same idempotency key/event id with different payload")
            else:
                conn.execute(
                    "INSERT INTO durable_business_state(state_key, state_json, state_sha256, "
                    "event_id, updated_at_ms) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(state_key) DO UPDATE SET state_json=excluded.state_json, "
                    "state_sha256=excluded.state_sha256, event_id=excluded.event_id, "
                    "updated_at_ms=excluded.updated_at_ms",
                    (key, state_text, state_sha, event_id, at),
                )
                conn.execute(
                    "INSERT INTO durable_outbox(observation_id, idempotency_key, event_id, "
                    "business_state_key, payload_json, payload_sha256, state, attempts, "
                    "lease_owner, lease_until_ms, last_error, created_at_ms, acked_at_ms) "
                    "VALUES (?,?,?,?,?,?,'PENDING',0,NULL,NULL,NULL,?,NULL)",
                    (event_id, idem, event_id, key, payload_text, payload_sha, at),
                )
                row = conn.execute(
                    "SELECT * FROM durable_outbox WHERE observation_id=?", (event_id,)).fetchone()
                record = _from_row(row)
            call_crash_hook(crash_hook, "BEFORE_COMMIT")
        call_crash_hook(crash_hook, "AFTER_COMMIT_BEFORE_RETURN")
        return record, duplicate

    def claim_for_delivery(self, consumer_id: str, *, lease_ms: int = 60000,
                           at_ms: int | None = None, limit: int = 16) -> list[OutboxRecord]:
        """Atomically claim up to ``limit`` deliverable rows for one consumer."""
        consumer_id = require_nonempty(consumer_id, "consumer_id")
        if not isinstance(limit, int) or limit <= 0:
            raise DurableCoreError("INVALID_ARGUMENT", "limit must be a positive int")
        at = now_ms() if at_ms is None else int(at_ms)
        claimed: list[OutboxRecord] = []
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM durable_outbox WHERE state IN ('PENDING','IN_FLIGHT') "
                "AND (lease_until_ms IS NULL OR lease_until_ms<=?) "
                "ORDER BY created_at_ms, observation_id LIMIT ?",
                (at, limit),
            ).fetchall()
            for row in rows:
                cur = conn.execute(
                    "UPDATE durable_outbox SET state='IN_FLIGHT', lease_owner=?, "
                    "lease_until_ms=?, attempts=attempts+1 "
                    "WHERE observation_id=? AND state IN ('PENDING','IN_FLIGHT') "
                    "AND (lease_until_ms IS NULL OR lease_until_ms<=?)",
                    (consumer_id, at + int(lease_ms), row["observation_id"], at),
                )
                if cur.rowcount == 1:
                    fresh = conn.execute(
                        "SELECT * FROM durable_outbox WHERE observation_id=?",
                        (row["observation_id"],)).fetchone()
                    claimed.append(_from_row(fresh))
        return claimed

    def acknowledge(self, observation_id: str, *, consumer_id: str, ack_id: str,
                    at_ms: int | None = None,
                    crash_hook: Callable[[str], None] | None = None) -> tuple[OutboxRecord, bool]:
        """Idempotent ACK.  A second ACK with the same ack_id returns the row."""
        observation_id = require_nonempty(observation_id, "observation_id")
        consumer_id = require_nonempty(consumer_id, "consumer_id")
        ack_id = require_nonempty(ack_id, "ack_id")
        at = now_ms() if at_ms is None else int(at_ms)
        duplicate = False
        with self.db.transaction() as conn:
            prior = conn.execute(
                "SELECT * FROM durable_outbox_acks WHERE observation_id=?",
                (observation_id,)).fetchone()
            if prior is not None:
                if prior["ack_id"] != ack_id:
                    raise DurableCoreError(ACK_ID_CONFLICT, "ack_id differs from stored ACK")
                duplicate = True
            row = conn.execute(
                "SELECT * FROM durable_outbox WHERE observation_id=?", (observation_id,)).fetchone()
            if row is None:
                raise DurableCoreError(OBSERVATION_UNKNOWN, "observation not found")
            if row["state"] == "ACKNOWLEDGED":
                if prior is None:
                    raise DurableCoreError(ACCEPT_STATE_INCONSISTENT,
                                           "ACKNOWLEDGED row without ACK record")
                record = _from_row(row)
            else:
                if row["state"] != "IN_FLIGHT" or row["lease_owner"] != consumer_id:
                    raise DurableCoreError(ACK_NOT_OWNER, "consumer does not own the lease")
                conn.execute(
                    "UPDATE durable_outbox SET state='ACKNOWLEDGED', lease_owner=NULL, "
                    "lease_until_ms=NULL, acked_at_ms=? WHERE observation_id=?",
                    (at, observation_id),
                )
                if prior is None:
                    conn.execute(
                        "INSERT INTO durable_outbox_acks(observation_id, ack_id, acknowledged_at_ms) "
                        "VALUES (?,?,?)", (observation_id, ack_id, at),
                    )
                fresh = conn.execute(
                    "SELECT * FROM durable_outbox WHERE observation_id=?", (observation_id,)).fetchone()
                record = _from_row(fresh)
            call_crash_hook(crash_hook, "BEFORE_COMMIT")
        call_crash_hook(crash_hook, "AFTER_COMMIT_BEFORE_RETURN")
        return record, duplicate

    def mark_delivery_failed(self, observation_id: str, *, consumer_id: str,
                             error: str, at_ms: int | None = None) -> OutboxRecord:
        """Release a failed lease so reconciliation can retry it immediately."""
        observation_id = require_nonempty(observation_id, "observation_id")
        consumer_id = require_nonempty(consumer_id, "consumer_id")
        at = now_ms() if at_ms is None else int(at_ms)
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM durable_outbox WHERE observation_id=?", (observation_id,)).fetchone()
            if row is None:
                raise DurableCoreError(OBSERVATION_UNKNOWN, "observation not found")
            if row["state"] == "IN_FLIGHT" and row["lease_owner"] == consumer_id:
                conn.execute(
                    "UPDATE durable_outbox SET state='PENDING', lease_owner=NULL, "
                    "lease_until_ms=NULL, last_error=? WHERE observation_id=?",
                    (str(error)[:500], observation_id),
                )
            fresh = conn.execute(
                "SELECT * FROM durable_outbox WHERE observation_id=?", (observation_id,)).fetchone()
        return _from_row(fresh)

    def reconcile(self, consumer_id: str, deliver: Callable[[OutboxRecord], Any], *,
                  lease_ms: int = 60000, max_rows: int = 16,
                  at_ms: int | None = None) -> list[dict]:
        """Claim -> deliver -> ACK.  Delivery must itself be idempotent.

        A crash between remote delivery and ACK, or a lost ACK, leaves the row
        IN_FLIGHT/unacknowledged.  The next call with an expired lease claims it
        again and re-delivers; the deterministic ack_id makes ACK idempotent.
        """
        results: list[dict] = []
        for record in self.claim_for_delivery(consumer_id, lease_ms=lease_ms,
                                              at_ms=at_ms, limit=max_rows):
            ack_id = f"{record.observation_id}:{record.payload_sha256}"
            try:
                deliver(record)
            except BaseException as exc:  # failure is recorded, never hidden
                after = self.mark_delivery_failed(
                    record.observation_id, consumer_id=consumer_id,
                    error=f"{type(exc).__name__}: {exc}", at_ms=at_ms)
                results.append({"observation_id": record.observation_id,
                                "status": "DELIVERY_FAILED", "attempts": after.attempts,
                                "error": str(exc)})
                continue
            acked, duplicate = self.acknowledge(
                record.observation_id, consumer_id=consumer_id, ack_id=ack_id, at_ms=at_ms)
            results.append({"observation_id": record.observation_id,
                            "status": "ACKNOWLEDGED", "duplicate_ack": duplicate,
                            "attempts": acked.attempts})
        return results

    def verify_consistency(self, business_state_key: str) -> dict:
        """Explicit consistency verdict; PENDING is recoverable, missing is not."""
        key = require_nonempty(business_state_key, "business_state_key")
        with self.db.connection() as conn:
            state = conn.execute(
                "SELECT * FROM durable_business_state WHERE state_key=?", (key,)).fetchone()
            rows = conn.execute(
                "SELECT * FROM durable_outbox WHERE business_state_key=? "
                "ORDER BY created_at_ms DESC, observation_id DESC LIMIT 1", (key,)).fetchall()
        if state is None or not rows:
            raise DurableCoreError(ACCEPT_STATE_INCONSISTENT,
                                   "business state exists without an observation row",
                                   business_state_key=key)
        record = _from_row(rows[0])
        verdict = "CONSISTENT" if record.state == "ACKNOWLEDGED" else "PENDING_OBSERVATION"
        return {"verdict": verdict, "business_state_sha256": state["state_sha256"],
                "observation_id": record.observation_id, "observation_state": record.state}
