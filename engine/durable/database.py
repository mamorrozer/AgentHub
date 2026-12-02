"""One SQLite database, one fail-closed policy, one explicit transaction.

TEST_ONLY / MOCK_PASS.  Policy is derived from the A6.1 ``sqlite_init.py``
mechanism (BEGIN IMMEDIATE DDL, bounded retry for transient lock races, hard
failure for permission/corruption), with one deliberate tightening demanded by
AH-DURABLE-CORE-01: READONLY is never treated as a transient Windows sharing
race.  Any database error is converted into a DurableCoreError; callers can
never observe a silent fallback.

This module does NOT promise atomicity across two database files.  Business
state and its observation event live in this one file and share one COMMIT.
"""
from __future__ import annotations

import os
import random
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from .errors import (
    DurableCoreError,
    SQLITE_BUSY_FAIL_CLOSED,
    SQLITE_CANTOPEN_FAIL_CLOSED,
    SQLITE_CORRUPT_FAIL_CLOSED,
    SQLITE_ERROR_FAIL_CLOSED,
    SQLITE_INIT_RACE_EXHAUSTED,
    SQLITE_IOERR_FAIL_CLOSED,
    SQLITE_LOCKED_FAIL_CLOSED,
    SQLITE_READONLY_FAIL_CLOSED,
)

SCHEMA_VERSION = 1

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS durable_challenges (
    challenge          TEXT PRIMARY KEY,
    purpose            TEXT NOT NULL,
    submission_binding TEXT NOT NULL,
    allowed_consumer   TEXT,
    consumer_id        TEXT,
    state              TEXT NOT NULL CHECK (state IN ('ISSUED', 'CONSUMED')),
    issued_at_ms       INTEGER NOT NULL,
    expires_at_ms      INTEGER NOT NULL,
    consumed_at_ms     INTEGER
);
CREATE INDEX IF NOT EXISTS durable_challenges_expiry
    ON durable_challenges(expires_at_ms);

CREATE TABLE IF NOT EXISTS durable_business_state (
    state_key     TEXT PRIMARY KEY,
    state_json    TEXT NOT NULL,
    state_sha256  TEXT NOT NULL,
    event_id      TEXT,
    updated_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS durable_outbox (
    observation_id  TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    event_id        TEXT NOT NULL,
    business_state_key TEXT NOT NULL,
    payload_json    TEXT NOT NULL,
    payload_sha256  TEXT NOT NULL,
    state           TEXT NOT NULL CHECK (state IN ('PENDING', 'IN_FLIGHT', 'ACKNOWLEDGED')),
    attempts        INTEGER NOT NULL DEFAULT 0,
    lease_owner     TEXT,
    lease_until_ms  INTEGER,
    last_error      TEXT,
    created_at_ms   INTEGER NOT NULL,
    acked_at_ms     INTEGER
);
CREATE INDEX IF NOT EXISTS durable_outbox_state
    ON durable_outbox(state, lease_until_ms);

CREATE TABLE IF NOT EXISTS durable_outbox_acks (
    observation_id    TEXT PRIMARY KEY,
    ack_id            TEXT NOT NULL,
    acknowledged_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS durable_receipts (
    receipt_id         TEXT PRIMARY KEY,
    consumer_id        TEXT NOT NULL,
    envelope_sha256    TEXT NOT NULL,
    attestation_sha256 TEXT NOT NULL,
    fact_sha256        TEXT NOT NULL,
    plan_id            TEXT NOT NULL,
    step_id            TEXT NOT NULL,
    envelope_version   INTEGER NOT NULL,
    state              TEXT NOT NULL,
    state_version      INTEGER NOT NULL DEFAULT 1,
    test_only          INTEGER NOT NULL CHECK (test_only IN (0, 1)),
    created_at_ms      INTEGER NOT NULL,
    updated_at_ms      INTEGER NOT NULL,
    UNIQUE (consumer_id, envelope_sha256)
);

CREATE TABLE IF NOT EXISTS durable_receipt_highwater (
    plan_id        TEXT NOT NULL,
    step_id        TEXT NOT NULL,
    consumer_id    TEXT NOT NULL,
    high_version   INTEGER NOT NULL,
    envelope_sha256 TEXT NOT NULL,
    PRIMARY KEY (plan_id, step_id, consumer_id)
);
"""

DEFAULT_TIMEOUT = 30.0
DEFAULT_BUSY_TIMEOUT_MS = 30000
DEFAULT_ATTEMPTS = 8


def _primary_code(exc: BaseException) -> int | None:
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int):
        return code
    return None


def is_lock_error(exc: BaseException) -> bool:
    """Only BUSY/LOCKED are retryable; everything else is permanent."""
    code = _primary_code(exc)
    if code in (5, 6):
        return True
    text = str(exc).lower()
    return "database is locked" in text or "database table is locked" in text


def map_sqlite_error(exc: BaseException, operation: str) -> DurableCoreError:
    """Convert any SQLite failure into a specific fail-closed reason code."""
    code = _primary_code(exc)
    name = getattr(exc, "sqlite_errorname", None) or ""
    text = str(exc).lower()
    if code == 5 or (code is None and "database is locked" in text and "table" not in text):
        mapped = SQLITE_BUSY_FAIL_CLOSED
    elif code == 6 or (code is None and "database table is locked" in text):
        mapped = SQLITE_LOCKED_FAIL_CLOSED
    elif code == 8 or "readonly" in text or "read-only" in text:
        mapped = SQLITE_READONLY_FAIL_CLOSED
    elif code in (11, 26) or "malformed" in text or "not a database" in text:
        mapped = SQLITE_CORRUPT_FAIL_CLOSED
    elif code == 14 or "unable to open database file" in text or "cannot open" in text:
        mapped = SQLITE_CANTOPEN_FAIL_CLOSED
    elif code == 10 or "i/o error" in text:
        mapped = SQLITE_IOERR_FAIL_CLOSED
    else:
        mapped = SQLITE_ERROR_FAIL_CLOSED
    return DurableCoreError(
        mapped, f"sqlite {operation} failed: {exc}",
        operation=operation, sqlite_errorcode=code, sqlite_errorname=name,
    )


def default_connect(path: str, *, timeout: float = DEFAULT_TIMEOUT,
                    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=timeout, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    return conn


class Database:
    """Owns one SQLite file and all schema initialization for the kernel."""

    def __init__(self, path: str, *, connect: Callable[..., sqlite3.Connection] | None = None,
                 attempts: int = DEFAULT_ATTEMPTS, timeout: float = DEFAULT_TIMEOUT,
                 busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
                 base_delay: float = 0.01, max_delay: float = 0.2,
                 migrate: Callable[[sqlite3.Connection], None] | None = None,
                 skip_init: bool = False):
        if not isinstance(path, str) or not path.strip():
            raise DurableCoreError("INVALID_ARGUMENT", "database path must be a non-empty string")
        self.path = os.path.abspath(path)
        self.connect = connect or default_connect
        self.attempts = int(attempts)
        self.timeout = float(timeout)
        self.busy_timeout_ms = int(busy_timeout_ms)
        self.base_delay = float(base_delay)
        self.max_delay = float(max_delay)
        self.migrate = migrate
        self.init_history: list[dict] = []
        parent = os.path.dirname(self.path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        if not skip_init:
            self.initialize()

    def initialize(self) -> dict:
        """Idempotent schema creation in ONE BEGIN IMMEDIATE transaction.

        Transient lock races get bounded exponential backoff with jitter.  A
        genuine readonly/corrupt/unopenable file, or exhausted retries, is a
        fail-closed error: the store is never used with a half-built schema.
        """
        history: list[dict] = []
        last: BaseException | None = None
        for attempt in range(1, self.attempts + 1):
            conn = None
            try:
                conn = self.connect(self.path, timeout=self.timeout,
                                    busy_timeout_ms=self.busy_timeout_ms)
                conn.row_factory = sqlite3.Row
                conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA_SQL.strip())
                if self.migrate is not None:
                    self.migrate(conn)
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                conn.commit()
                self.init_history = history
                return {
                    "path": self.path, "attempts": attempt,
                    "transient_retries": attempt - 1,
                    "user_version": SCHEMA_VERSION,
                    "history": list(history),
                }
            except BaseException as exc:
                last = exc
                if conn is not None:
                    try:
                        conn.rollback()
                    except sqlite3.Error:
                        pass
                code = _primary_code(exc) if isinstance(exc, sqlite3.Error) else None
                name = getattr(exc, "sqlite_errorname", None) or ""
                transient = isinstance(exc, sqlite3.Error) and is_lock_error(exc)
                history.append({
                    "attempt": attempt,
                    "error": f"{type(exc).__name__}: {exc}",
                    "sqlite_errorcode": code,
                    "sqlite_errorname": name,
                    "transient": transient,
                })
                if not transient:
                    mapped = map_sqlite_error(exc, "initialize")
                    mapped.details["attempts"] = attempt
                    mapped.details["history"] = list(history)
                    self.init_history = history
                    raise mapped from exc
                if attempt >= self.attempts:
                    break
                delay = min(self.max_delay, self.base_delay * (2 ** (attempt - 1)))
                time.sleep(delay + random.uniform(0, delay * 0.25))
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
        self.init_history = history
        raise DurableCoreError(
            SQLITE_INIT_RACE_EXHAUSTED,
            f"schema initialization exhausted {self.attempts} attempts: {last}",
            path=self.path, attempts=self.attempts, history=list(history),
        )

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Open one connection; every SQLite error is mapped, never swallowed."""
        conn = None
        try:
            conn = self.connect(self.path, timeout=self.timeout,
                                busy_timeout_ms=self.busy_timeout_ms)
            conn.row_factory = sqlite3.Row
            yield conn
        except sqlite3.Error as exc:
            raise map_sqlite_error(exc, "connect") from exc
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """One writer transaction.  Caller code and the event write share it."""
        with self.connection() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.commit()
            except BaseException as exc:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                if isinstance(exc, sqlite3.Error):
                    raise map_sqlite_error(exc, "transaction") from exc
                raise
