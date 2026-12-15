"""Durable at-most-once launch journal with optional external rollback anchor.

The SQLite hash chain detects local corruption but is not a rollback anchor.
Production callers must inject an independently operated, pinned anchor. A
missing or divergent anchor fails closed; this module never adopts a local head
as a production trust root.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import re
import secrets
import sqlite3
import time
from typing import Protocol, Sequence

from .keys import KeyPurpose, TrustCatalogue, VerificationError, verify_envelope
from .protocol import canonical, digest


class StateError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class ReplayAnchor(Protocol):
    """External append-only head service returning signed, fresh envelopes."""

    def read_head(self, journal_id: str, challenge_nonce: str) -> object: ...

    def compare_and_append(
        self,
        journal_id: str,
        expected_sequence: int,
        expected_head: str,
        records: Sequence[tuple[int, str]],
        challenge_nonce: str,
    ) -> object: ...


ACTIVE_STATES = frozenset((
    "CONSUMED", "PREPARING", "PREPARED", "STARTING", "RUNNING", "CANCELLING",
))
TERMINAL_STATES = frozenset((
    "NOT_STARTED", "UNKNOWN", "SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT",
))
TRANSITIONS = {
    "CONSUMED": {"PREPARING", "NOT_STARTED", "UNKNOWN"},
    "PREPARING": {"PREPARED", "NOT_STARTED", "UNKNOWN"},
    "PREPARED": {"STARTING", "NOT_STARTED", "UNKNOWN"},
    "STARTING": {"RUNNING", "UNKNOWN"},
    "RUNNING": {"CANCELLING", "SUCCEEDED", "FAILED", "UNKNOWN"},
    "CANCELLING": {"CANCELLED", "TIMEOUT", "UNKNOWN"},
    "UNKNOWN": set(), "NOT_STARTED": set(), "SUCCEEDED": set(),
    "FAILED": set(), "CANCELLED": set(), "TIMEOUT": set(),
}
_FACT_FOR_STATE = {
    "PREPARED": "resume_permit",
    "RUNNING": "launch_fact",
    "SUCCEEDED": "outcome_fact",
    "FAILED": "outcome_fact",
    "CANCELLED": "outcome_fact",
    "TIMEOUT": "outcome_fact",
}
_LAUNCH_COLUMNS = (
    "launch_id", "grant_id", "nonce", "request_sha256",
    "service_instance", "state", "fact_sha256", "facts_json",
)


class ReplayJournal:
    """SQLite state ledger. ``anchor=None`` is strictly local/test evidence."""

    def __init__(self, path, *, anchor: ReplayAnchor | None = None,
                 anchor_catalogue: TrustCatalogue | None = None,
                 journal_id: str | None = None, nonce_capacity: int = 4096):
        self.path = Path(path)
        self.anchor = anchor
        self.anchor_catalogue = anchor_catalogue
        self.journal_id = journal_id
        self.nonce_capacity = int(nonce_capacity)
        if self.nonce_capacity < 1:
            raise ValueError("nonce_capacity must be positive")
        if anchor is not None and (type(journal_id) is not str or not journal_id):
            raise ValueError("journal_id is required with an external anchor")
        if anchor is None and anchor_catalogue is not None:
            raise ValueError("anchor_catalogue requires an external anchor")
        if anchor is not None and not isinstance(anchor_catalogue, TrustCatalogue):
            raise StateError("HOST_REPLAY_ANCHOR_TRUST_REQUIRED")
        if not self.path.parent.is_dir():
            raise StateError("HOST_STATE_DIRECTORY_MISSING")
        deadline = time.monotonic() + 10.0
        while True:
            try:
                with self._db() as db:
                    db.execute("PRAGMA journal_mode=WAL")
                    db.executescript('''
                        CREATE TABLE IF NOT EXISTS launches (
                            launch_id TEXT PRIMARY KEY, grant_id TEXT UNIQUE NOT NULL,
                            nonce TEXT UNIQUE NOT NULL, request_sha256 TEXT NOT NULL,
                            service_instance TEXT NOT NULL, state TEXT NOT NULL,
                            fact_sha256 TEXT);
                        CREATE TABLE IF NOT EXISTS events (
                            seq INTEGER PRIMARY KEY, payload TEXT NOT NULL,
                            previous_sha256 TEXT NOT NULL, event_sha256 TEXT NOT NULL);
                        CREATE TABLE IF NOT EXISTS dispatch_nonces (
                            nonce TEXT PRIMARY KEY, expires_at INTEGER NOT NULL,
                            service_instance TEXT NOT NULL);
                    ''')
                    columns = {row[1] for row in db.execute("PRAGMA table_info(launches)")}
                    if "facts_json" not in columns:
                        # Additive migration: old event payloads remain byte-identical;
                        # audit normalizes their absent fact map as the empty object.
                        try:
                            db.execute("ALTER TABLE launches ADD COLUMN facts_json TEXT NOT NULL DEFAULT '{}' ")
                        except sqlite3.OperationalError as exc:
                            # A peer initialized the same schema between our check
                            # and ALTER; the duplicate column is already the desired state.
                            if "duplicate column" not in str(exc).lower():
                                raise
                break
            except sqlite3.OperationalError as exc:
                # Two host processes may initialize the same journal concurrently
                # (e.g. competing supervisors). Schema creation is idempotent, so
                # retry a transient lock/read-only window instead of failing the
                # whole port before any supervision work happens.
                low = str(exc).lower()
                if (not any(k in low for k in ("locked", "busy", "readonly"))
                        or time.monotonic() >= deadline):
                    raise
                time.sleep(0.05)
        self._assert_anchor_matches()

    @property
    def production_anchored(self) -> bool:
        return bool(
            self.anchor is not None
            and isinstance(self.anchor_catalogue, TrustCatalogue)
            and callable(getattr(self.anchor, "read_head", None))
            and callable(getattr(self.anchor, "compare_and_append", None))
        )

    def _verify_anchor_envelope(self, envelope, *, operation, challenge_nonce):
        try:
            payload = verify_envelope(
                envelope, self.anchor_catalogue,
                expected_purpose=KeyPurpose.REPLAY_ANCHOR,
                expected_operation=operation,
                now=int(time.time()), max_lifetime=60,
            )
        except VerificationError as exc:
            raise StateError("HOST_REPLAY_ANCHOR_SIGNATURE_INVALID") from exc
        if (type(payload) is not dict
                or set(payload) != {"schema", "journal_id", "sequence", "head", "challenge_nonce"}
                or payload.get("schema") != "agenthub.host-replay-anchor/1"
                or payload.get("journal_id") != self.journal_id
                or payload.get("challenge_nonce") != challenge_nonce
                or type(payload.get("sequence")) is not int
                or payload["sequence"] < 0
                or type(payload.get("head")) is not str
                or not re.fullmatch(r"[0-9a-f]{64}", payload["head"])
                or (payload["sequence"] == 0 and payload["head"] != "0" * 64)):
            raise StateError("HOST_REPLAY_ANCHOR_RESPONSE_INVALID")
        return payload["sequence"], payload["head"]

    def _read_anchor_head(self):
        try:
            challenge_nonce = secrets.token_urlsafe(32)
            return self._verify_anchor_envelope(
                self.anchor.read_head(self.journal_id, challenge_nonce),
                operation="replay-anchor-head", challenge_nonce=challenge_nonce,
            )
        except StateError:
            raise
        except Exception as exc:
            raise StateError("HOST_REPLAY_ANCHOR_UNAVAILABLE") from exc

    def _append_anchor(self, prior_seq, prior_head, records, new_seq, new_head):
        try:
            challenge_nonce = secrets.token_urlsafe(32)
            receipt = self.anchor.compare_and_append(
                self.journal_id, prior_seq, prior_head, records, challenge_nonce
            )
            if self._verify_anchor_envelope(
                receipt, operation="replay-anchor-append", challenge_nonce=challenge_nonce,
            ) != (new_seq, new_head):
                raise StateError("HOST_REPLAY_ANCHOR_RECEIPT_MISMATCH")
        except StateError:
            raise
        except Exception as exc:
            raise StateError("HOST_REPLAY_ANCHOR_WRITE_FAILED") from exc

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _normalized_launch(payload):
        if type(payload) is not dict or "launch_id" not in payload:
            raise ValueError("invalid launch event")
        row = {key: payload[key] for key in _LAUNCH_COLUMNS if key in payload}
        row.setdefault("facts_json", "{}")
        if set(row) != set(_LAUNCH_COLUMNS):
            raise ValueError("incomplete launch event")
        facts = json.loads(row["facts_json"])
        if type(facts) is not dict:
            raise ValueError("invalid fact map")
        return row

    def _head(self, db):
        row = db.execute("SELECT seq,event_sha256 FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        return (int(row["seq"]), row["event_sha256"]) if row else (0, "0" * 64)

    def _audit(self, db):
        previous = "0" * 64
        launch_projection = {}
        nonce_projection = {}
        count = 0
        try:
            for event in db.execute("SELECT * FROM events ORDER BY seq"):
                count += 1
                if event["seq"] != count or event["previous_sha256"] != previous:
                    return dict(valid=False, events=count, anchor=previous)
                payload = json.loads(event["payload"])
                actual = digest(dict(seq=count, payload=payload, previous_sha256=previous))
                if actual != event["event_sha256"]:
                    return dict(valid=False, events=count, anchor=previous)
                if payload.get("_record_type") == "dispatch_nonce":
                    nonce = payload["nonce"]
                    nonce_projection[nonce] = {
                        "nonce": nonce,
                        "expires_at": payload["expires_at"],
                        "service_instance": payload["service_instance"],
                    }
                else:
                    row = self._normalized_launch(payload)
                    launch_projection[row["launch_id"]] = row
                previous = actual
            stored_launches = {
                row["launch_id"]: self._normalized_launch(dict(row))
                for row in db.execute("SELECT * FROM launches")
            }
            stored_nonces = {
                row["nonce"]: dict(row)
                for row in db.execute("SELECT * FROM dispatch_nonces")
            }
            valid = stored_launches == launch_projection and stored_nonces == nonce_projection
        except (KeyError, ValueError, TypeError, json.JSONDecodeError):
            valid = False
        return dict(valid=valid, events=count, anchor=previous)

    def _assert_anchor_matches(self):
        with self._db() as db:
            db.execute("BEGIN")
            try:
                report = self._audit(db)
                if not report["valid"]:
                    raise StateError("HOST_JOURNAL_INTEGRITY_FAILED")
                if self.anchor is not None:
                    local = self._head(db)
                    try:
                        external = self._read_anchor_head()
                    except Exception as exc:
                        if isinstance(exc, StateError):
                            raise
                        raise StateError("HOST_REPLAY_ANCHOR_UNAVAILABLE") from exc
                    if external != local:
                        raise StateError("HOST_REPLAY_ANCHOR_MISMATCH")
            finally:
                db.execute("ROLLBACK")

    def audit(self):
        with self._db() as db:
            db.execute("BEGIN")
            try:
                report = self._audit(db)
                if report["valid"] and self.anchor is not None:
                    try:
                        report["external_anchor"] = self._read_anchor_head() == self._head(db)
                    except Exception:
                        report["external_anchor"] = False
                    if not report["external_anchor"]:
                        report["valid"] = False
                else:
                    report["external_anchor"] = None
                return report
            finally:
                db.execute("ROLLBACK")

    @contextmanager
    def _transaction(self):
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                if not self._audit(db)["valid"]:
                    raise StateError("HOST_JOURNAL_INTEGRITY_FAILED")
                prior_seq, prior_head = self._head(db)
                if self.anchor is not None:
                    try:
                        if self._read_anchor_head() != (prior_seq, prior_head):
                            raise StateError("HOST_REPLAY_ANCHOR_MISMATCH")
                    except StateError:
                        raise
                    except Exception as exc:
                        raise StateError("HOST_REPLAY_ANCHOR_UNAVAILABLE") from exc
                yield db
                new_seq, new_head = self._head(db)
                if self.anchor is not None and new_seq != prior_seq:
                    records = [
                        (int(row["seq"]), row["event_sha256"])
                        for row in db.execute(
                            "SELECT seq,event_sha256 FROM events WHERE seq>? ORDER BY seq",
                            (prior_seq,),
                        )
                    ]
                    self._append_anchor(prior_seq, prior_head, records, new_seq, new_head)
                try:
                    db.execute("COMMIT")
                except Exception as exc:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise StateError("HOST_STATE_COMMIT_UNKNOWN") from exc
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    @staticmethod
    def _insert_event(db, payload):
        last = db.execute("SELECT seq,event_sha256 FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        seq, previous = (last["seq"] + 1, last["event_sha256"]) if last else (1, "0" * 64)
        event_hash = digest(dict(seq=seq, payload=payload, previous_sha256=previous))
        db.execute(
            "INSERT INTO events VALUES (?,?,?,?)",
            (seq, canonical(payload).decode("utf-8"), previous, event_hash),
        )

    def _event(self, db, launch_id):
        row = dict(db.execute("SELECT * FROM launches WHERE launch_id=?", (launch_id,)).fetchone())
        self._insert_event(db, row)

    def consume(self, grant_id, nonce, request_sha256, launch_id, service_instance):
        try:
            with self._transaction() as db:
                db.execute(
                    "INSERT INTO launches VALUES (?,?,?,?,?,?,NULL,'{}')",
                    (launch_id, grant_id, nonce, request_sha256, service_instance, "CONSUMED"),
                )
                self._event(db, launch_id)
        except sqlite3.IntegrityError:
            raise StateError("GRANT_REPLAYED") from None

    def get(self, launch_id):
        with self._db() as db:
            db.execute("BEGIN")
            try:
                report = self._audit(db)
                if not report["valid"]:
                    raise StateError("HOST_JOURNAL_INTEGRITY_FAILED")
                if self.anchor is not None and self._read_anchor_head() != self._head(db):
                    raise StateError("HOST_REPLAY_ANCHOR_MISMATCH")
                row = db.execute("SELECT * FROM launches WHERE launch_id=?", (launch_id,)).fetchone()
                if row is None:
                    raise StateError("LAUNCH_UNKNOWN")
                return {key: row[key] for key in _LAUNCH_COLUMNS if key != "facts_json"}
            finally:
                db.execute("ROLLBACK")

    def get_facts(self, launch_id):
        with self._db() as db:
            db.execute("BEGIN")
            try:
                report = self._audit(db)
                if not report["valid"]:
                    raise StateError("HOST_JOURNAL_INTEGRITY_FAILED")
                if self.anchor is not None and self._read_anchor_head() != self._head(db):
                    raise StateError("HOST_REPLAY_ANCHOR_MISMATCH")
                row = db.execute("SELECT facts_json FROM launches WHERE launch_id=?", (launch_id,)).fetchone()
                if row is None:
                    raise StateError("LAUNCH_UNKNOWN")
                return json.loads(row["facts_json"])
            finally:
                db.execute("ROLLBACK")

    def transition(self, launch_id, state, *, expected_state, fact_name=None,
                   fact_envelope=None, fact_sha256=None):
        with self._transaction() as db:
            row = db.execute("SELECT * FROM launches WHERE launch_id=?", (launch_id,)).fetchone()
            if (row is None or type(expected_state) is not str or row["state"] != expected_state
                    or state not in TRANSITIONS.get(expected_state, set())):
                raise StateError("ILLEGAL_LIFECYCLE_TRANSITION")
            required_fact = _FACT_FOR_STATE.get(state)
            if required_fact is not None:
                if fact_name != required_fact or type(fact_envelope) is not dict:
                    raise StateError("LIFECYCLE_FACT_REQUIRED")
            elif fact_name is not None or fact_envelope is not None or fact_sha256 is not None:
                raise StateError("LIFECYCLE_FACT_UNEXPECTED")
            facts = json.loads(row["facts_json"] or "{}")
            if fact_name is not None:
                if fact_name in facts:
                    raise StateError("LIFECYCLE_FACT_ALREADY_RECORDED")
                encoded = canonical(fact_envelope).decode("utf-8")
                envelope_sha = digest(fact_envelope)
                if fact_sha256 is not None and fact_sha256 != envelope_sha:
                    raise StateError("LIFECYCLE_FACT_DIGEST_MISMATCH")
                facts[fact_name] = json.loads(encoded)
                fact_sha256 = envelope_sha
            db.execute(
                "UPDATE launches SET state=?,fact_sha256=COALESCE(?,fact_sha256),facts_json=? WHERE launch_id=?",
                (state, fact_sha256, canonical(facts).decode("utf-8"), launch_id),
            )
            self._event(db, launch_id)

    def burn_dispatch_nonce(self, nonce: str, expires_at: int, service_instance: str, *, now: int):
        if (type(nonce) is not str or not nonce or type(expires_at) is not int
                or type(now) is not int or expires_at <= now
                or type(service_instance) is not str or not service_instance):
            raise StateError("DISPATCH_NONCE_INVALID")
        try:
            with self._transaction() as db:
                if db.execute("SELECT 1 FROM dispatch_nonces WHERE nonce=?", (nonce,)).fetchone():
                    raise StateError("DISPATCH_NONCE_REPLAYED")
                active = db.execute(
                    "SELECT count(*) FROM dispatch_nonces WHERE expires_at>?", (now,)
                ).fetchone()[0]
                if active >= self.nonce_capacity:
                    raise StateError("DISPATCH_NONCE_CAPACITY")
                db.execute(
                    "INSERT INTO dispatch_nonces VALUES (?,?,?)",
                    (nonce, expires_at, service_instance),
                )
                self._insert_event(db, {
                    "_record_type": "dispatch_nonce",
                    "nonce": nonce,
                    "expires_at": expires_at,
                    "service_instance": service_instance,
                })
        except sqlite3.IntegrityError:
            raise StateError("DISPATCH_NONCE_REPLAYED") from None

    def _nonce_count(self, now: int | None = None):
        with self._db() as db:
            if now is None:
                return db.execute("SELECT count(*) FROM dispatch_nonces").fetchone()[0]
            return db.execute("SELECT count(*) FROM dispatch_nonces WHERE expires_at>?", (now,)).fetchone()[0]

    def recover(self, service_instance):
        affected = []
        with self._transaction() as db:
            rows = db.execute(
                "SELECT launch_id,state FROM launches WHERE state NOT IN "
                "('NOT_STARTED','UNKNOWN','SUCCEEDED','FAILED','CANCELLED','TIMEOUT') "
                "AND service_instance<>? ORDER BY launch_id",
                (service_instance,),
            ).fetchall()
            for row in rows:
                launch_id = row["launch_id"]
                db.execute("UPDATE launches SET state='UNKNOWN' WHERE launch_id=?", (launch_id,))
                self._event(db, launch_id)
                affected.append(launch_id)
        return affected
