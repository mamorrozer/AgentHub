"""Durable broker store (SQLite, single-winner transactions).

The store is the Authority's task/attempt/budget book, the Host's grant
consumption point in the default (no-RC1) backend, and the launch/outcome/event
audit trail.  Every mutation uses ``BEGIN IMMEDIATE``; the grant consumption is
a conditional UPDATE whose row count is the single-winner proof.
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .canonical import iso_micro, iso_sec, parse_json_canonical, sha256_hex
from .errors import (ATTEMPT_NOT_FOUND, ATTEMPT_NOT_LAUNCHABLE, BrokerError,
                     BUDGET_EXHAUSTED, GRANT_CONSUMED, GRANT_EXPIRED,
                     GRANT_UNKNOWN, INTENT_STATE_INVALID, LAUNCH_NOT_FOUND,
                     REVIEW_REQUEST_NOT_FOUND, SCHEMA_INVALID)

SCHEMA_VERSION = 1

MIGRATION = """
CREATE TABLE IF NOT EXISTS schema_meta (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL,
    description TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    attempt_id TEXT NOT NULL UNIQUE,
    task_spec_json TEXT NOT NULL,
    executor_identity TEXT NOT NULL,
    executor_sid TEXT NOT NULL,
    expected_answer INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS attempts (
    attempt_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    state TEXT NOT NULL,
    budget_total INTEGER NOT NULL DEFAULT 1,
    budget_reserved INTEGER NOT NULL DEFAULT 0,
    budget_used INTEGER NOT NULL DEFAULT 0,
    grant_id TEXT,
    launch_id TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (budget_total = 1),
    CHECK (budget_reserved IN (0,1)),
    CHECK (budget_used IN (0,1)),
    CHECK (budget_reserved + budget_used <= budget_total)
);

CREATE TABLE IF NOT EXISTS grants (
    grant_id TEXT PRIMARY KEY,
    nonce TEXT NOT NULL UNIQUE,
    plan_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    body_sha256 TEXT NOT NULL,
    signed_sha256 TEXT NOT NULL,
    signed_json TEXT NOT NULL,
    body_json TEXT NOT NULL,
    issued_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    consumed INTEGER NOT NULL DEFAULT 0 CHECK (consumed IN (0,1)),
    consumed_at TEXT,
    consumer_id TEXT,
    mode TEXT NOT NULL,
    test_only INTEGER NOT NULL DEFAULT 1 CHECK (test_only = 1),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_grants_attempt ON grants(attempt_id);

CREATE TABLE IF NOT EXISTS launch_intents (
    intent_id TEXT PRIMARY KEY,
    grant_id TEXT NOT NULL UNIQUE,
    attempt_id TEXT NOT NULL,
    state TEXT NOT NULL,
    request_json TEXT NOT NULL,
    host_instance_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_intents_attempt ON launch_intents(attempt_id);

CREATE TABLE IF NOT EXISTS launches (
    launch_id TEXT PRIMARY KEY,
    intent_id TEXT NOT NULL UNIQUE,
    grant_id TEXT NOT NULL UNIQUE,
    attempt_id TEXT NOT NULL,
    started INTEGER NOT NULL CHECK (started IN (0,1)),
    pid INTEGER NOT NULL,
    process_start_time_utc TEXT NOT NULL,
    creation_ticks INTEGER NOT NULL,
    executor_token_sid TEXT NOT NULL,
    image_path TEXT NOT NULL,
    job_name TEXT NOT NULL,
    backend_id TEXT NOT NULL,
    execution_mode TEXT NOT NULL,
    isolation_claim TEXT NOT NULL,
    fact_hex_json TEXT NOT NULL,
    fact_b64_json TEXT NOT NULL,
    fact_sha256 TEXT NOT NULL,
    a6_fact_sha256 TEXT NOT NULL,
    stdout_path TEXT NOT NULL,
    stderr_path TEXT NOT NULL,
    artifact_path TEXT NOT NULL,
    timeout_seconds INTEGER NOT NULL,
    spawned_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_launches_attempt ON launches(attempt_id);

CREATE TABLE IF NOT EXISTS outcomes (
    launch_id TEXT PRIMARY KEY,
    outcome TEXT NOT NULL,
    exit_code INTEGER NOT NULL,
    timed_out INTEGER NOT NULL CHECK (timed_out IN (0,1)),
    tree_empty INTEGER NOT NULL CHECK (tree_empty IN (0,1)),
    tree_active_processes INTEGER NOT NULL,
    tree_source TEXT NOT NULL,
    launch_fact_sha256 TEXT NOT NULL,
    stdout_sha256 TEXT NOT NULL,
    stderr_sha256 TEXT NOT NULL,
    artifact_sha256 TEXT,
    fact_hex_json TEXT NOT NULL,
    fact_b64_json TEXT NOT NULL,
    fact_sha256 TEXT NOT NULL,
    a6_fact_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reviews (
    review_id TEXT PRIMARY KEY,
    attempt_id TEXT NOT NULL UNIQUE,
    launch_id TEXT NOT NULL,
    grant_id TEXT NOT NULL,
    artifact_path TEXT NOT NULL,
    artifact_sha256 TEXT NOT NULL,
    launch_fact_sha256 TEXT NOT NULL,
    outcome_fact_sha256 TEXT NOT NULL,
    state TEXT NOT NULL,
    decision TEXT,
    detail_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    decided_at TEXT
);

CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_entity ON events(entity, entity_id);

CREATE TRIGGER IF NOT EXISTS events_no_update
BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete
BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;

INSERT OR IGNORE INTO schema_meta(version, applied_at, description)
VALUES (1, '2026-12-01T00:00:00Z', 'AH trusted worker launch broker v1');
"""

ATTEMPT_TERMINAL = frozenset({
    "SUCCEEDED", "FAILED", "NOT_STARTED", "UNKNOWN", "BLOCKED",
    "REVIEW_ACCEPTED", "REVIEW_REJECTED",
})


def _j(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _rowdict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


class BrokerStore:
    def __init__(self, path: str | os.PathLike[str]):
        self.path = os.fspath(path)
        self._initialized = False

    def connect(self) -> sqlite3.Connection:
        parent = Path(self.path).parent
        if not parent.exists():
            raise BrokerError("STORE_UNAVAILABLE", f"parent directory missing: {parent}")
        conn = sqlite3.connect(self.path, timeout=20.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 20000")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        if self._initialized:
            return
        conn = self.connect()
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA synchronous = FULL")
            conn.executescript(MIGRATION)
            row = conn.execute("SELECT MAX(version) AS v FROM schema_meta").fetchone()
            if not row or row["v"] != SCHEMA_VERSION:
                raise BrokerError(SCHEMA_INVALID, "broker store schema version mismatch")
        finally:
            conn.close()
        self._initialized = True

    # ---------------------------------------------------------------- tasks
    def create_task(self, *, task_id: str, plan_id: str, step_id: str, run_id: str,
                    attempt_id: str, task_spec: dict, executor_identity: str,
                    executor_sid: str, expected_answer: int) -> dict:
        for name, value in (("task_id", task_id), ("plan_id", plan_id),
                            ("step_id", step_id), ("run_id", run_id),
                            ("attempt_id", attempt_id),
                            ("executor_identity", executor_identity),
                            ("executor_sid", executor_sid)):
            if not isinstance(value, str) or not value:
                raise BrokerError(SCHEMA_INVALID, f"{name} must be non-empty")
        if not isinstance(task_spec, dict) or not isinstance(expected_answer, int):
            raise BrokerError(SCHEMA_INVALID, "task_spec/answer invalid")
        now = iso_micro()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if existing:
                row = dict(existing)
                if row["attempt_id"] != attempt_id or row["expected_answer"] != expected_answer:
                    raise BrokerError(SCHEMA_INVALID, "task_id reused with different attempt")
                attempt = conn.execute(
                    "SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
                return {"task": row, "attempt": dict(attempt)}
            conn.execute(
                "INSERT INTO tasks(task_id,plan_id,step_id,run_id,attempt_id,"
                "task_spec_json,executor_identity,executor_sid,expected_answer,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (task_id, plan_id, step_id, run_id, attempt_id, _j(task_spec),
                 executor_identity, executor_sid, expected_answer, now))
            conn.execute(
                "INSERT INTO attempts(attempt_id,task_id,plan_id,step_id,run_id,state,"
                "budget_total,budget_reserved,budget_used,created_at,updated_at)"
                " VALUES(?,?,?,?,?,'READY',1,0,0,?,?)",
                (attempt_id, task_id, plan_id, step_id, run_id, now, now))
            conn.execute(
                "INSERT INTO events(entity,entity_id,event_type,detail_json,created_at)"
                " VALUES('attempt',?,'ATTEMPT_CREATED',?,?)",
                (attempt_id, _j({"task_id": task_id, "plan_id": plan_id,
                                 "step_id": step_id, "run_id": run_id}), now))
            task = dict(conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone())
            attempt = dict(conn.execute(
                "SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone())
            return {"task": task, "attempt": attempt}

    def get_attempt(self, attempt_id: str) -> dict:
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
        finally:
            conn.close()
        if not row:
            raise BrokerError(ATTEMPT_NOT_FOUND, attempt_id)
        return dict(row)

    def get_task(self, task_id: str) -> dict:
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if not row:
                raise BrokerError(ATTEMPT_NOT_FOUND, task_id)
            out = dict(row)
            out["task_spec"] = json.loads(out.pop("task_spec_json"))
            return out
        finally:
            conn.close()

    def get_attempt_with_task(self, attempt_id: str) -> dict:
        conn = self.connect()
        try:
            attempt = conn.execute(
                "SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            if not attempt:
                raise BrokerError(ATTEMPT_NOT_FOUND, attempt_id)
            task = conn.execute(
                "SELECT * FROM tasks WHERE attempt_id=?", (attempt_id,)).fetchone()
        finally:
            conn.close()
        out = dict(attempt)
        out["task"] = dict(task)
        out["task"]["task_spec"] = json.loads(out["task"].pop("task_spec_json"))
        return out

    def reserve_budget(self, attempt_id: str) -> dict:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            if not row:
                raise BrokerError(ATTEMPT_NOT_FOUND, attempt_id)
            state = row["state"]
            if state != "READY" or row["budget_reserved"] or row["budget_used"]:
                raise BrokerError(ATTEMPT_NOT_LAUNCHABLE,
                                  f"attempt state {state} is not launchable")
            conn.execute(
                "UPDATE attempts SET budget_reserved=1, state='GRANT_ISSUED',"
                " updated_at=? WHERE attempt_id=?", (iso_micro(), attempt_id))
            conn.execute(
                "INSERT INTO events(entity,entity_id,event_type,detail_json,created_at)"
                " VALUES('attempt',?,'BUDGET_RESERVED',?,?)",
                (attempt_id, _j({"total": row["budget_total"]}), iso_micro()))
            return dict(conn.execute(
                "SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone())

    def set_attempt_grant(self, attempt_id: str, grant_id: str) -> None:
        with self.transaction() as conn:
            conn.execute("UPDATE attempts SET grant_id=?, updated_at=? WHERE attempt_id=?",
                         (grant_id, iso_micro(), attempt_id))

    def release_budget(self, attempt_id: str, *, reason: str) -> None:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            if not row:
                raise BrokerError(ATTEMPT_NOT_FOUND, attempt_id)
            if row["budget_used"]:
                raise BrokerError(SCHEMA_INVALID, "cannot release a used budget")
            conn.execute(
                "UPDATE attempts SET budget_reserved=0, budget_used=0, state='NOT_STARTED',"
                " last_error=NULL, updated_at=? WHERE attempt_id=?",
                (iso_micro(), attempt_id))
            conn.execute(
                "INSERT INTO events(entity,entity_id,event_type,detail_json,created_at)"
                " VALUES('attempt',?,'BUDGET_RELEASED',?,?)",
                (attempt_id, _j({"reason": reason}), iso_micro()))

    def consume_budget(self, attempt_id: str, *, reason: str) -> None:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            if not row:
                raise BrokerError(ATTEMPT_NOT_FOUND, attempt_id)
            if row["budget_used"]:
                return
            if not row["budget_reserved"]:
                raise BrokerError(SCHEMA_INVALID, "no reserved budget to consume")
            conn.execute(
                "UPDATE attempts SET budget_reserved=0, budget_used=1, updated_at=?"
                " WHERE attempt_id=?", (iso_micro(), attempt_id))
            conn.execute(
                "INSERT INTO events(entity,entity_id,event_type,detail_json,created_at)"
                " VALUES('attempt',?,'BUDGET_CONSUMED',?,?)",
                (attempt_id, _j({"reason": reason}), iso_micro()))

    def mark_attempt(self, attempt_id: str, state: str, *, error: str | None = None,
                     launch_id: str | None = None) -> None:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            if not row:
                raise BrokerError(ATTEMPT_NOT_FOUND, attempt_id)
            conn.execute(
                "UPDATE attempts SET state=?, last_error=?, launch_id=COALESCE(?,launch_id),"
                " updated_at=? WHERE attempt_id=?",
                (state, error, launch_id, iso_micro(), attempt_id))
            conn.execute(
                "INSERT INTO events(entity,entity_id,event_type,detail_json,created_at)"
                " VALUES('attempt',?,?,?,?)",
                (attempt_id, "ATTEMPT_" + state, _j({"error": error}), iso_micro()))

    def attempt_summary(self, attempt_id: str) -> dict:
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            if not row:
                raise BrokerError(ATTEMPT_NOT_FOUND, attempt_id)
            return dict(row)
        finally:
            conn.close()

    # --------------------------------------------------------------- grants
    def record_grant(self, *, body: dict, signed: dict, body_sha256: str,
                     signed_sha256: str) -> dict:
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM grants WHERE grant_id=?", (body["grant_id"],)).fetchone()
            if existing:
                if dict(existing)["body_sha256"] != body_sha256:
                    raise BrokerError(GRANT_UNKNOWN, "grant id reused with other body")
                return dict(existing)
            conn.execute(
                "INSERT INTO grants(grant_id,nonce,plan_id,step_id,run_id,attempt_id,"
                "body_sha256,signed_sha256,signed_json,body_json,issued_at,expires_at,"
                "mode,test_only,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
                (body["grant_id"], body["nonce"], body["plan_id"], body["step_id"],
                 body["run_id"], body["attempt_id"], body_sha256, signed_sha256,
                 _j(signed), _j(body), body["issued_at"], body["expires_at"],
                 body["mode"], iso_micro()))
            return dict(conn.execute(
                "SELECT * FROM grants WHERE grant_id=?", (body["grant_id"],)).fetchone())

    def get_grant(self, grant_id: str) -> dict:
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM grants WHERE grant_id=?", (grant_id,)).fetchone()
            if not row:
                raise BrokerError(GRANT_UNKNOWN, grant_id)
            out = dict(row)
            out["body"] = parse_json_canonical(out.pop("body_json").encode("utf-8"))
            out["signed"] = parse_json_canonical(out.pop("signed_json").encode("utf-8"))
            return out
        finally:
            conn.close()

    def consume_grant(self, grant_id: str, consumer_id: str,
                      expected_body_sha256: str) -> dict:
        """Atomic single-winner consumption.  Returns the grant row."""
        now = iso_sec()
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM grants WHERE grant_id=?", (grant_id,)).fetchone()
            if not row:
                raise BrokerError(GRANT_UNKNOWN, grant_id)
            row = dict(row)
            if row["body_sha256"] != expected_body_sha256:
                raise BrokerError(GRANT_UNKNOWN, "grant body hash changed in store")
            if row["consumed"]:
                raise BrokerError(GRANT_CONSUMED,
                                  f"grant already consumed by {row['consumer_id']}")
            if row["expires_at"] <= now:
                raise BrokerError(GRANT_EXPIRED, "grant expired before consumption")
            updated = conn.execute(
                "UPDATE grants SET consumed=1, consumed_at=?, consumer_id=?"
                " WHERE grant_id=? AND consumed=0", (now, consumer_id, grant_id))
            if updated.rowcount != 1:
                raise BrokerError(GRANT_CONSUMED, "lost the single-winner race")
            conn.execute(
                "INSERT INTO events(entity,entity_id,event_type,detail_json,created_at)"
                " VALUES('grant',?,'GRANT_CONSUMED',?,?)",
                (grant_id, _j({"consumer_id": consumer_id}), now))
            return dict(conn.execute(
                "SELECT * FROM grants WHERE grant_id=?", (grant_id,)).fetchone())

    # -------------------------------------------------------------- intents
    def mirror_consumed(self, grant_id: str, consumer_id: str) -> None:
        """Best-effort mirror when the authoritative Grant store is external."""
        with self.transaction() as conn:
            conn.execute(
                "UPDATE grants SET consumed=1, consumed_at=?, consumer_id=?"
                " WHERE grant_id=? AND consumed=0", (iso_sec(), consumer_id, grant_id))

    def create_intent(self, *, intent_id: str, grant_id: str, attempt_id: str,
                      request: dict, host_instance_id: str) -> dict:
        now = iso_micro()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM launch_intents WHERE grant_id=?", (grant_id,)).fetchone()
            if existing:
                out = dict(existing)
                if out["attempt_id"] != attempt_id:
                    raise BrokerError(INTENT_STATE_INVALID,
                                      "grant already bound to another attempt")
                return out
            conn.execute(
                "INSERT INTO launch_intents(intent_id,grant_id,attempt_id,state,"
                "request_json,host_instance_id,created_at,updated_at)"
                " VALUES(?,?,?,'CONSUMED',?,?,?,?)",
                (intent_id, grant_id, attempt_id, _j(request), host_instance_id, now, now))
            conn.execute(
                "INSERT INTO events(entity,entity_id,event_type,detail_json,created_at)"
                " VALUES('intent',?,'INTENT_CREATED',?,?)",
                (intent_id, _j({"grant_id": grant_id}), now))
            return dict(conn.execute(
                "SELECT * FROM launch_intents WHERE intent_id=?", (intent_id,)).fetchone())

    def get_intent(self, intent_id: str) -> dict:
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT * FROM launch_intents WHERE intent_id=?", (intent_id,)).fetchone()
            if not row:
                raise BrokerError(INTENT_STATE_INVALID, intent_id)
            out = dict(row)
            out["request"] = json.loads(out.pop("request_json"))
            return out
        finally:
            conn.close()

    def get_intent_by_grant(self, grant_id: str) -> dict | None:
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT * FROM launch_intents WHERE grant_id=?", (grant_id,)).fetchone()
            if not row:
                return None
            out = dict(row)
            out["request"] = json.loads(out.pop("request_json"))
            return out
        finally:
            conn.close()

    def set_intent_state(self, intent_id: str, state: str, *, detail: dict | None = None) -> None:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM launch_intents WHERE intent_id=?", (intent_id,)).fetchone()
            if not row:
                raise BrokerError(INTENT_STATE_INVALID, intent_id)
            conn.execute("UPDATE launch_intents SET state=?, updated_at=? WHERE intent_id=?",
                         (state, iso_micro(), intent_id))
            conn.execute(
                "INSERT INTO events(entity,entity_id,event_type,detail_json,created_at)"
                " VALUES('intent',?,?,?,?)",
                (intent_id, "INTENT_" + state, _j(detail or {}), iso_micro()))

    # -------------------------------------------------------------- launches
    def record_launch(self, *, launch: dict, fact_hex: dict, fact_b64: dict,
                      fact_sha256: str, a6_fact_sha256: str) -> dict:
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM launches WHERE launch_id=?", (launch["launch_id"],)).fetchone()
            if existing:
                return dict(existing)
            conn.execute(
                "INSERT INTO launches(launch_id,intent_id,grant_id,attempt_id,started,pid,"
                "process_start_time_utc,creation_ticks,executor_token_sid,image_path,"
                "job_name,backend_id,execution_mode,isolation_claim,fact_hex_json,"
                "fact_b64_json,fact_sha256,a6_fact_sha256,stdout_path,stderr_path,"
                "artifact_path,timeout_seconds,spawned_at,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (launch["launch_id"], launch["intent_id"], launch["grant_id"],
                 launch["attempt_id"], 1 if launch["started"] else 0, launch["pid"],
                 launch["process_start_time_utc"], launch["creation_ticks"],
                 launch["executor_token_sid"], launch["image_path"], launch["job_name"],
                 launch["backend_id"], launch["execution_mode"], launch["isolation_claim"],
                 _j(fact_hex), _j(fact_b64), fact_sha256, a6_fact_sha256,
                 launch["stdout_path"], launch["stderr_path"], launch["artifact_path"],
                 launch["timeout_seconds"], launch["spawned_at"], iso_micro()))
            conn.execute(
                "INSERT INTO events(entity,entity_id,event_type,detail_json,created_at)"
                " VALUES('launch',?,'LAUNCH_RECORDED',?,?)",
                (launch["launch_id"],
                 _j({"pid": launch["pid"], "started": launch["started"],
                     "fact_sha256": fact_sha256}), iso_micro()))
            return dict(conn.execute(
                "SELECT * FROM launches WHERE launch_id=?", (launch["launch_id"],)).fetchone())

    def get_launch(self, launch_id: str) -> dict:
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM launches WHERE launch_id=?", (launch_id,)).fetchone()
            if not row:
                raise BrokerError(LAUNCH_NOT_FOUND, launch_id)
            out = dict(row)
            out["fact_hex"] = parse_json_canonical(out.pop("fact_hex_json").encode("utf-8"))
            out["fact_b64"] = parse_json_canonical(out.pop("fact_b64_json").encode("utf-8"))
            return out
        finally:
            conn.close()

    def get_launch_by_intent(self, intent_id: str) -> dict | None:
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT * FROM launches WHERE intent_id=?", (intent_id,)).fetchone()
            if not row:
                return None
            out = dict(row)
            out["fact_hex"] = parse_json_canonical(out.pop("fact_hex_json").encode("utf-8"))
            out["fact_b64"] = parse_json_canonical(out.pop("fact_b64_json").encode("utf-8"))
            return out
        finally:
            conn.close()

    # --------------------------------------------------------------- outcomes
    def record_outcome(self, *, launch_id: str, outcome: dict, fact_hex: dict,
                       fact_b64: dict, fact_sha256: str,
                       a6_fact_sha256: str) -> dict:
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM outcomes WHERE launch_id=?", (launch_id,)).fetchone()
            if existing:
                return dict(existing)
            conn.execute(
                "INSERT INTO outcomes(launch_id,outcome,exit_code,timed_out,"
                "tree_empty,tree_active_processes,tree_source,launch_fact_sha256,"
                "stdout_sha256,stderr_sha256,artifact_sha256,fact_hex_json,"
                "fact_b64_json,fact_sha256,a6_fact_sha256,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (launch_id, outcome["outcome"], outcome["exit_code"],
                 1 if outcome["timed_out"] else 0, 1 if outcome["tree_empty"] else 0,
                 outcome["tree_active_processes"], outcome.get("tree_source", "UNKNOWN"),
                 outcome["launch_fact_sha256"],
                 outcome["stdout_sha256"], outcome["stderr_sha256"],
                 outcome["artifact_sha256"], _j(fact_hex), _j(fact_b64),
                 fact_sha256, a6_fact_sha256, iso_micro()))
            conn.execute(
                "INSERT INTO events(entity,entity_id,event_type,detail_json,created_at)"
                " VALUES('launch',?,'OUTCOME_RECORDED',?,?)",
                (launch_id, _j({"outcome": outcome["outcome"],
                                "exit_code": outcome["exit_code"],
                                "timed_out": outcome["timed_out"],
                                "fact_sha256": fact_sha256}), iso_micro()))
            return dict(conn.execute(
                "SELECT * FROM outcomes WHERE launch_id=?", (launch_id,)).fetchone())

    def get_outcome(self, launch_id: str) -> dict | None:
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT * FROM outcomes WHERE launch_id=?", (launch_id,)).fetchone()
            if not row:
                return None
            out = dict(row)
            out["fact_hex"] = parse_json_canonical(out.pop("fact_hex_json").encode("utf-8"))
            out["fact_b64"] = parse_json_canonical(out.pop("fact_b64_json").encode("utf-8"))
            return out
        finally:
            conn.close()

    def unfinished_launches(self) -> list[dict]:
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT l.* FROM launches l LEFT JOIN outcomes o ON o.launch_id=l.launch_id"
                " WHERE o.launch_id IS NULL AND l.started=1 ORDER BY l.created_at").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def orphan_intents(self) -> list[dict]:
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT i.* FROM launch_intents i LEFT JOIN launches l ON l.intent_id=i.intent_id"
                " WHERE l.intent_id IS NULL AND i.state IN ('CONSUMED','PRESTART_BLOCKED')"
                " ORDER BY i.created_at").fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["request"] = json.loads(item.pop("request_json"))
                out.append(item)
            return out
        finally:
            conn.close()

    # --------------------------------------------------------------- reviews
    def create_review(self, *, review_id: str, attempt_id: str, launch_id: str,
                      grant_id: str, artifact_path: str, artifact_sha256: str,
                      launch_fact_sha256: str, outcome_fact_sha256: str,
                      detail: dict) -> dict:
        now = iso_micro()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM reviews WHERE attempt_id=?", (attempt_id,)).fetchone()
            if existing:
                return dict(existing)
            conn.execute(
                "INSERT INTO reviews(review_id,attempt_id,launch_id,grant_id,"
                "artifact_path,artifact_sha256,launch_fact_sha256,outcome_fact_sha256,"
                "state,detail_json,created_at) VALUES(?,?,?,?,?,?,?,?, 'PENDING',?,?)",
                (review_id, attempt_id, launch_id, grant_id, artifact_path,
                 artifact_sha256, launch_fact_sha256, outcome_fact_sha256, _j(detail), now))
            conn.execute(
                "INSERT INTO events(entity,entity_id,event_type,detail_json,created_at)"
                " VALUES('review',?,'REVIEW_REQUESTED',?,?)",
                (review_id, _j({"attempt_id": attempt_id, "launch_id": launch_id}), now))
            return dict(conn.execute(
                "SELECT * FROM reviews WHERE review_id=?", (review_id,)).fetchone())

    def get_review_by_attempt(self, attempt_id: str) -> dict | None:
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT * FROM reviews WHERE attempt_id=?", (attempt_id,)).fetchone()
            if not row:
                return None
            out = dict(row)
            out["detail"] = json.loads(out.pop("detail_json"))
            return out
        finally:
            conn.close()

    def pending_reviews(self) -> list[dict]:
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT * FROM reviews WHERE state='PENDING' ORDER BY created_at").fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["detail"] = json.loads(item.pop("detail_json"))
                out.append(item)
            return out
        finally:
            conn.close()

    def decide_review(self, review_id: str, *, decision: str, detail: dict) -> dict:
        if decision not in ("REVIEW_ACCEPTED_TEST_ONLY", "REVIEW_REJECTED"):
            raise BrokerError(SCHEMA_INVALID, "unknown review decision")
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM reviews WHERE review_id=?", (review_id,)).fetchone()
            if not row:
                raise BrokerError(REVIEW_REQUEST_NOT_FOUND, review_id)
            if row["state"] != "PENDING":
                return dict(row)
            conn.execute(
                "UPDATE reviews SET state=?, decision=?, detail_json=?, decided_at=?"
                " WHERE review_id=?", (decision, decision, _j(detail), iso_micro(), review_id))
            conn.execute(
                "INSERT INTO events(entity,entity_id,event_type,detail_json,created_at)"
                " VALUES('review',?,?,?,?)",
                (review_id, "REVIEW_" + decision, _j(detail), iso_micro()))
            return dict(conn.execute(
                "SELECT * FROM reviews WHERE review_id=?", (review_id,)).fetchone())

    # ---------------------------------------------------------------- events
    def append_event(self, *, entity: str, entity_id: str, event_type: str,
                     detail: dict | None = None) -> None:
        conn = self.connect()
        try:
            conn.execute(
                "INSERT INTO events(entity,entity_id,event_type,detail_json,created_at)"
                " VALUES(?,?,?,?,?)",
                (entity, entity_id, event_type, _j(detail or {}), iso_micro()))
        finally:
            conn.close()

    def events(self, entity: str, entity_id: str) -> list[dict]:
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT * FROM events WHERE entity=? AND entity_id=? ORDER BY event_id",
                (entity, entity_id)).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["detail"] = json.loads(item.pop("detail_json"))
                out.append(item)
            return out
        finally:
            conn.close()

    def all_events(self) -> list[dict]:
        conn = self.connect()
        try:
            rows = conn.execute("SELECT * FROM events ORDER BY event_id").fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["detail"] = json.loads(item.pop("detail_json"))
                out.append(item)
            return out
        finally:
            conn.close()

    def state_dump(self) -> dict:
        conn = self.connect()
        try:
            return {
                "tasks": [dict(r) for r in conn.execute("SELECT * FROM tasks").fetchall()],
                "attempts": [dict(r) for r in conn.execute("SELECT * FROM attempts").fetchall()],
                "grants": [dict(r) for r in conn.execute(
                    "SELECT grant_id,consumed,consumed_at,consumer_id FROM grants").fetchall()],
                "intents": [dict(r) for r in conn.execute(
                    "SELECT intent_id,grant_id,attempt_id,state FROM launch_intents").fetchall()],
                "launches": [dict(r) for r in conn.execute(
                    "SELECT launch_id,intent_id,grant_id,attempt_id,started,pid,"
                    "process_start_time_utc,fact_sha256 FROM launches").fetchall()],
                "outcomes": [dict(r) for r in conn.execute(
                    "SELECT launch_id,outcome,exit_code,timed_out,tree_empty,fact_sha256"
                    " FROM outcomes").fetchall()],
                "reviews": [dict(r) for r in conn.execute(
                    "SELECT review_id,attempt_id,state,decision FROM reviews").fetchall()],
            }
        finally:
            conn.close()
