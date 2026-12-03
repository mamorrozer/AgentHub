# -*- coding: utf-8 -*-
"""N02 ledger: drafts, approvals, executions and events in one SQLite file.

This is NOT the LB02-A worker queue.  There is no worker table, no lease token,
no claim, and no requeue-on-expiry.  A background scan can only insert
``RECEIVED`` drafts; nothing can move a task to execution except an explicit
local approval plus an explicit local ``task-run``.

State machine (one direction, no automatic transitions):

    RECEIVED --approve(local console)--> APPROVED --run(local console)--> RUNNING
       |                                    |                             |
       +--reject--> REJECTED                +--content change--> INVALIDATED
                                                                          |
                                     SUCCEEDED / FAILED / UNCERTAIN <-----+
                                                                          |
    RUNNING --crash: local task-reconcile(local console)--> UNCERTAIN ----+
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = "agenthub.n02.ledger/1"

RECEIVED = "RECEIVED"
APPROVED = "APPROVED"
RUNNING = "RUNNING"
SUCCEEDED = "SUCCEEDED"
FAILED = "FAILED"
UNCERTAIN = "UNCERTAIN"
REJECTED = "REJECTED"
INVALIDATED = "INVALIDATED"

STATES = (RECEIVED, APPROVED, RUNNING, SUCCEEDED, FAILED, UNCERTAIN, REJECTED, INVALIDATED)
ACTIVE = (RECEIVED, APPROVED, RUNNING)


class StoreError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _loads(text, fallback):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return fallback


DDL = """
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    content_sha256 TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    draft_path TEXT NOT NULL,
    project_id TEXT NOT NULL,
    project_identity TEXT NOT NULL,
    draft_schema TEXT NOT NULL DEFAULT 'agenthub.n02.task-draft/1',
    mode TEXT NOT NULL DEFAULT 'L0',
    template TEXT NOT NULL DEFAULT 'L0_deterministic',
    engineering_id TEXT NOT NULL DEFAULT '',
    input_digest TEXT NOT NULL DEFAULT '',
    policy_digest TEXT NOT NULL DEFAULT '',
    task_key TEXT NOT NULL DEFAULT '',
    workflow TEXT,
    handoff TEXT,
    goal TEXT NOT NULL,
    constraints TEXT NOT NULL,
    allowed_files TEXT NOT NULL,
    expected_artifacts TEXT NOT NULL,
    required_capabilities TEXT NOT NULL,
    preferred_worker TEXT NOT NULL,
    budget TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    state TEXT NOT NULL,
    received_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    submitted_by TEXT NOT NULL,
    approved_at TEXT,
    approved_by TEXT,
    approval_digest TEXT,
    approval_expires_at TEXT,
    approval_console TEXT,
    authorization TEXT,
    reservation_id INTEGER,
    execution_started_at TEXT,
    execution_finished_at TEXT,
    plan_id TEXT,
    plan_sha256 TEXT,
    controller_status TEXT,
    result_status TEXT,
    result_sha256 TEXT,
    result_bytes INTEGER,
    result_rel_path TEXT,
    export_rel_path TEXT,
    export_sha256 TEXT,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS artifacts (
    task_id TEXT NOT NULL,
    name TEXT NOT NULL,
    step_id TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    rel_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (task_id, step_id, name)
);
CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    state TEXT,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS rejects (
    file_sha256 TEXT PRIMARY KEY,
    file_name TEXT NOT NULL,
    code TEXT NOT NULL,
    detail TEXT,
    at TEXT NOT NULL
);
"""


class TaskStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.db_path))
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA busy_timeout=3000")
        self.db.executescript(DDL)
        self._migrate()
        self.db.commit()

    def _migrate(self) -> None:
        """Add N04.1 bridge columns to an existing ledger, non-destructively."""
        existing = {row[1] for row in self.db.execute("PRAGMA table_info(tasks)")}
        additions = {
            "draft_schema": "TEXT NOT NULL DEFAULT 'agenthub.n02.task-draft/1'",
            "mode": "TEXT NOT NULL DEFAULT 'L0'",
            "template": "TEXT NOT NULL DEFAULT 'L0_deterministic'",
            "engineering_id": "TEXT NOT NULL DEFAULT ''",
            "input_digest": "TEXT NOT NULL DEFAULT ''",
            "policy_digest": "TEXT NOT NULL DEFAULT ''",
            "task_key": "TEXT NOT NULL DEFAULT ''",
            "workflow": "TEXT",
            "handoff": "TEXT",
        }
        for name, ddl in additions.items():
            if name not in existing:
                self.db.execute("ALTER TABLE tasks ADD COLUMN %s %s" % (name, ddl))
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_tasks_task_key ON tasks(task_key)")
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_tasks_content ON tasks(content_sha256)")

    def close(self) -> None:
        try:
            self.db.close()
        except sqlite3.Error:
            pass

    # ------------------------------------------------------------- events
    def event(self, task_id, action: str, *, actor: str, state: str | None = None,
              detail=None) -> None:
        self.db.execute(
            "INSERT INTO events(task_id, at, actor, action, state, detail) VALUES (?,?,?,?,?,?)",
            (task_id, _now(), str(actor)[:80], str(action)[:60], state,
             None if detail is None else _json(detail)[:2000]))
        self.db.commit()

    def events(self, task_id: str, limit: int = 30) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM events WHERE task_id = ? ORDER BY event_id DESC LIMIT ?",
            (task_id, max(1, min(limit, 200)))).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["detail"] = _loads(item.get("detail"), None)
            out.append(item)
        return out

    # ------------------------------------------------------------- receive
    def find_by_idempotency(self, key: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM tasks WHERE idempotency_key = ?", (key,)).fetchone()

    def find_by_content(self, digest: str) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT * FROM tasks WHERE content_sha256 = ? ORDER BY received_at LIMIT 1",
            (digest,)).fetchone()

    def find_by_task_key(self, key: str) -> sqlite3.Row | None:
        if not key:
            return None
        return self.db.execute(
            "SELECT * FROM tasks WHERE task_key = ? ORDER BY received_at LIMIT 1",
            (key,)).fetchone()

    def find(self, task_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()

    def receive(self, payload: dict, *, draft_path: str, file_sha256: str,
                submitted_by: str, actor: str) -> dict:
        """Insert a RECEIVED task under one cross-process write-intent lock.

        The four duplicate gates are read-then-insert.  ``BEGIN IMMEDIATE``
        serialises them across processes; without it two panels can both pass
        the content gate and create two rows for one submission.
        """
        if self.db.in_transaction:
            self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            result = self._receive_locked(payload, draft_path=draft_path,
                                          file_sha256=file_sha256,
                                          submitted_by=submitted_by, actor=actor)
        except Exception:
            self.db.rollback()
            raise
        self.db.commit()
        return result

    def _receive_locked(self, payload: dict, *, draft_path: str, file_sha256: str,
                        submitted_by: str, actor: str) -> dict:
        """Body of :meth:`receive`; the caller already holds the write intent."""
        existing_id = self.find(payload["task_id"])
        if existing_id is not None:
            if existing_id["content_sha256"] != payload["content_sha256"]:
                raise StoreError("TASK_ID_CONFLICT",
                                 "task_id %s already exists with different content"
                                 % payload["task_id"])
            self.event(payload["task_id"], "duplicate_draft", actor=actor,
                       state=existing_id["state"],
                       detail={"via": "task_id", "file_sha256": file_sha256})
            return {"result": "duplicate", "task": self.view(existing_id),
                    "duplicate_of": payload["task_id"]}

        existing_key = self.find_by_idempotency(payload["idempotency_key"])
        if existing_key is not None:
            if existing_key["content_sha256"] != payload["content_sha256"]:
                raise StoreError("IDEMPOTENCY_CONFLICT",
                                 "idempotency_key was already used with a different payload")
            self.event(existing_key["task_id"], "duplicate_draft", actor=actor,
                       state=existing_key["state"],
                       detail={"via": "idempotency_key", "file_sha256": file_sha256})
            return {"result": "duplicate", "task": self.view(existing_key),
                    "duplicate_of": existing_key["task_id"]}

        # Content identity is the last duplicate gate: a fresh task_id and a
        # fresh idempotency_key cannot turn the same request into a second
        # execution (N04 would dedupe it as well, but N02 must never create the
        # second task in the first place).
        existing_content = self.find_by_content(payload["content_sha256"])
        if existing_content is not None:
            self.event(existing_content["task_id"], "duplicate_draft", actor=actor,
                       state=existing_content["state"],
                       detail={"via": "content_sha256", "file_sha256": file_sha256,
                               "new_task_id": payload["task_id"]})
            return {"result": "duplicate", "task": self.view(existing_content),
                    "duplicate_of": existing_content["task_id"]}

        # Engineering identity is firmer than content: different metadata
        # (requirement ids, risk notes) must not turn the same source+template+
        # goal+owned area into a second execution.  N04 would answer
        # ALREADY_ASSIGNED; N02 stops it before a new task row exists.
        existing_task_key = self.find_by_task_key(payload.get("task_key") or "")
        if existing_task_key is not None:
            self.event(existing_task_key["task_id"], "duplicate_draft", actor=actor,
                       state=existing_task_key["state"],
                       detail={"via": "task_key", "file_sha256": file_sha256,
                               "new_task_id": payload["task_id"],
                               "task_key": payload.get("task_key")})
            return {"result": "duplicate", "task": self.view(existing_task_key),
                    "duplicate_of": existing_task_key["task_id"]}

        stamp = _now()
        self.db.execute(
            """INSERT INTO tasks(task_id, idempotency_key, content_sha256, file_sha256,
                   draft_path, project_id, project_identity, draft_schema, mode, template,
                   engineering_id, input_digest, policy_digest, task_key, workflow,
                   handoff,
                   goal, constraints,
                   allowed_files, expected_artifacts, required_capabilities,
                   preferred_worker, budget, expires_at, state, received_at, updated_at,
                   submitted_by)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (payload["task_id"], payload["idempotency_key"], payload["content_sha256"],
             file_sha256, draft_path, payload["project_id"], payload["project_identity"],
             payload.get("draft_schema") or "agenthub.n02.task-draft/1",
             payload.get("mode") or "L0",
             payload.get("template") or "L0_deterministic",
             payload.get("engineering_id") or "", payload.get("input_digest") or "",
             payload.get("policy_digest") or "", payload.get("task_key") or "",
             _json(payload.get("workflow")) if payload.get("workflow") is not None else None,
             _json(payload.get("handoff")) if payload.get("handoff") is not None else None,
             payload["goal"], _json(payload["constraints"]),
             _json(payload["allowed_files"]), _json(payload["expected_artifacts"]),
             _json(payload["required_capabilities"]), payload["preferred_worker"],
             _json(payload["budget"]), payload["expires_at"], RECEIVED, stamp, stamp,
             submitted_by))
        self.db.commit()
        self.event(payload["task_id"], "receive_draft", actor=actor, state=RECEIVED,
                   detail={"content_sha256": payload["content_sha256"],
                           "file_sha256": file_sha256,
                           "allowed_files": len(payload["allowed_files"])})
        return {"result": "created", "task": self.view(self.find(payload["task_id"]))}

    def record_reject(self, *, file_sha256: str, file_name: str, code: str, detail: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO rejects(file_sha256, file_name, code, detail, at) VALUES (?,?,?,?,?)",
            (file_sha256, file_name[:200], code[:80], str(detail)[:600], _now()))
        self.db.commit()

    def last_reject(self, file_sha256: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM rejects WHERE file_sha256 = ?",
                               (file_sha256,)).fetchone()

    # ------------------------------------------------------------- approval
    def approve(self, task_id: str, *, approved_by: str, digest: str,
                expires_at: str, console: str) -> sqlite3.Row:
        row = self.require(task_id)
        if row["state"] != RECEIVED:
            raise StoreError("STATE", "only a RECEIVED draft can be approved (current: %s)"
                             % row["state"])
        stamp = _now()
        self.db.execute(
            """UPDATE tasks SET state = ?, approved_at = ?, approved_by = ?, approval_digest = ?,
                   approval_expires_at = ?, approval_console = ?, updated_at = ?
               WHERE task_id = ?""",
            (APPROVED, stamp, approved_by[:60], digest, expires_at, console[:120], stamp, task_id))
        self.db.commit()
        self.event(task_id, "approve", actor=approved_by, state=APPROVED,
                   detail={"approval_digest": digest, "approval_expires_at": expires_at,
                           "console": console})
        return self.require(task_id)

    def reject(self, task_id: str, *, reason: str, actor: str) -> sqlite3.Row:
        row = self.require(task_id)
        if row["state"] not in (RECEIVED, APPROVED):
            raise StoreError("STATE", "cannot reject a %s task" % row["state"])
        stamp = _now()
        self.db.execute(
            "UPDATE tasks SET state = ?, last_error = ?, updated_at = ? WHERE task_id = ?",
            (REJECTED, str(reason)[:300], stamp, task_id))
        self.db.commit()
        self.event(task_id, "reject", actor=actor, state=REJECTED, detail={"reason": reason})
        return self.require(task_id)

    def invalidate(self, task_id: str, *, reason: str, actor: str) -> sqlite3.Row:
        stamp = _now()
        self.db.execute(
            "UPDATE tasks SET state = ?, last_error = ?, updated_at = ? WHERE task_id = ?",
            (INVALIDATED, str(reason)[:300], stamp, task_id))
        self.db.commit()
        self.event(task_id, "approval_invalidated", actor=actor, state=INVALIDATED,
                   detail={"reason": reason})
        return self.require(task_id)

    # ------------------------------------------------------------- execution
    def begin_execution(self, task_id: str, *, approval_digest: str,
                        moment: str | None = None) -> sqlite3.Row:
        """Atomically move APPROVED -> RUNNING.

        The single conditional UPDATE is the only gate between approval and
        execution: state, digest, approval expiry and draft expiry are all
        re-checked inside the same SQLite statement, so two concurrent
        ``task-run`` processes cannot both win and an expired approval cannot
        slip through between a read-only preflight and the actual start.
        """
        stamp = moment or _now()
        cursor = self.db.execute(
            """UPDATE tasks
                   SET state = ?, execution_started_at = ?, updated_at = ?
                 WHERE task_id = ? AND state = ? AND approval_digest = ?
                   AND approval_expires_at IS NOT NULL AND approval_expires_at > ?
                   AND expires_at > ?""",
            (RUNNING, stamp, stamp, task_id, APPROVED, approval_digest, stamp, stamp))
        self.db.commit()
        if cursor.rowcount != 1:
            fresh = self.require(task_id)
            raise StoreError(
                "STATE_TRANSITION_REFUSED",
                "APPROVED->RUNNING refused atomically (state=%s, approval_expires_at=%s, "
                "draft_expires_at=%s)" % (fresh["state"], fresh["approval_expires_at"],
                                         fresh["expires_at"]))
        self.event(task_id, "execute_start", actor="local-user", state=RUNNING,
                   detail={"approval_digest": approval_digest,
                           "approval_expires_at": self.require(task_id)["approval_expires_at"]})
        return self.require(task_id)

    def attach_plan(self, task_id: str, *, plan_id: str, plan_sha256: str,
                    authorization: dict | None = None) -> sqlite3.Row:
        """Record the plan (and optionally the authorization) on a RUNNING task."""
        row = self.require(task_id)
        if row["state"] != RUNNING:
            raise StoreError("STATE", "plan can only be attached while RUNNING (current: %s)"
                             % row["state"])
        stamp = _now()
        payload = _json(authorization) if authorization is not None else row["authorization"]
        reservation = (authorization or {}).get("reservation_id") \
            if authorization is not None else row["reservation_id"]
        cursor = self.db.execute(
            """UPDATE tasks SET plan_id = ?, plan_sha256 = ?, authorization = ?,
                   reservation_id = ?, updated_at = ?
                 WHERE task_id = ? AND state = ?""",
            (plan_id, plan_sha256, payload, reservation, stamp, task_id, RUNNING))
        self.db.commit()
        if cursor.rowcount != 1:
            raise StoreError("STATE_TRANSITION_REFUSED",
                             "plan attach refused: task is no longer RUNNING")
        self.event(task_id, "plan_attached", actor="local-user", state=RUNNING,
                   detail={"plan_id": plan_id, "plan_sha256": plan_sha256,
                           "authorization_code": (authorization or {}).get("code")})
        return self.require(task_id)

    def mark_uncertain(self, task_id: str, *, reason: str, controller_status: str,
                       actor: str = "local-user") -> sqlite3.Row:
        """Close a RUNNING task as UNCERTAIN. Never replays anything."""
        row = self.require(task_id)
        if row["state"] != RUNNING:
            raise StoreError("STATE", "only a RUNNING task can be closed as UNCERTAIN "
                             "(current: %s)" % row["state"])
        stamp = _now()
        cursor = self.db.execute(
            """UPDATE tasks SET state = ?, execution_finished_at = ?, controller_status = ?,
                   result_status = ?, last_error = ?, updated_at = ?
                 WHERE task_id = ? AND state = ?""",
            (UNCERTAIN, stamp, controller_status[:80], UNCERTAIN, str(reason)[:300],
             stamp, task_id, RUNNING))
        self.db.commit()
        if cursor.rowcount != 1:
            raise StoreError("STATE_TRANSITION_REFUSED",
                             "RUNNING->UNCERTAIN refused: task is no longer RUNNING")
        self.event(task_id, "execution_uncertain", actor=actor, state=UNCERTAIN,
                   detail={"reason": reason, "controller_status": controller_status,
                           "replay": "FORBIDDEN"})
        return self.require(task_id)

    def reopen_for_repair(self, task_id: str, *, step_id: str, actor: str) -> sqlite3.Row:
        """FAILED -> RUNNING for an explicit local targeted repair.

        The caller must have re-checked the original approval binding and
        expiry (``approval.check_repair``).  This is not an approval; it is a
        local retry of one failed step under the existing approval.
        """
        row = self.require(task_id)
        if row["state"] != FAILED:
            raise StoreError("STATE", "only a FAILED task can be repaired (current: %s)"
                             % row["state"])
        stamp = _now()
        self.db.execute(
            "UPDATE tasks SET state = ?, updated_at = ? WHERE task_id = ? AND state = ?",
            (RUNNING, stamp, task_id, FAILED))
        self.db.commit()
        self.event(task_id, "repair_start", actor=actor, state=RUNNING,
                   detail={"step_id": step_id, "policy": "targeted-only",
                           "budget": "unchanged", "replay": "explicit-local"})
        return self.require(task_id)

    def finish(self, task_id: str, *, state: str, controller_status: str,
               result: dict) -> sqlite3.Row:
        if state not in (SUCCEEDED, FAILED, UNCERTAIN):
            raise StoreError("STATE", "finish state must be SUCCEEDED, FAILED or UNCERTAIN")
        stamp = _now()
        cursor = self.db.execute(
            """UPDATE tasks SET state = ?, execution_finished_at = ?, controller_status = ?,
                   result_status = ?, result_sha256 = ?, result_bytes = ?, result_rel_path = ?,
                   export_rel_path = ?, export_sha256 = ?, updated_at = ?
               WHERE task_id = ? AND state = ?""",
            (state, stamp, controller_status, result.get("status"), result.get("result_sha256"),
             result.get("result_bytes"), result.get("result_rel_path"),
             result.get("export_rel_path"), result.get("export_sha256"), stamp, task_id, RUNNING))
        self.db.commit()
        if cursor.rowcount != 1:
            raise StoreError("STATE_TRANSITION_REFUSED",
                             "terminal finish refused: task is no longer RUNNING")
        self.event(task_id, "execute_finish", actor="local-user", state=state,
                   detail={"controller_status": controller_status,
                           "artifacts": len(result.get("artifacts") or []),
                           "result_sha256": result.get("result_sha256")})
        return self.require(task_id)

    def add_artifact(self, task_id: str, *, name: str, step_id: str, sha256: str,
                     size: int, rel_path: str) -> None:
        self.db.execute(
            """INSERT OR REPLACE INTO artifacts(task_id, name, step_id, sha256, size, rel_path, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (task_id, name, step_id, sha256, size, rel_path, _now()))
        self.db.commit()

    def artifacts(self, task_id: str) -> list[dict]:
        return [dict(row) for row in self.db.execute(
            "SELECT name, step_id, sha256, size, rel_path FROM artifacts WHERE task_id = ? ORDER BY step_id, name",
            (task_id,)).fetchall()]

    # ------------------------------------------------------------- reads
    def require(self, task_id: str) -> sqlite3.Row:
        row = self.find(task_id)
        if row is None:
            raise StoreError("NOT_FOUND", "no such task: %s" % task_id)
        return row

    def view(self, row: sqlite3.Row) -> dict:
        out = dict(row)
        for key in ("constraints", "allowed_files", "expected_artifacts",
                    "required_capabilities", "budget", "authorization", "workflow", "handoff"):
            out[key] = _loads(out.get(key), None)
        out["artifact_count"] = self.db.execute(
            "SELECT COUNT(*) FROM artifacts WHERE task_id = ?", (row["task_id"],)).fetchone()[0]
        return out

    def task(self, task_id: str) -> dict:
        return self.view(self.require(task_id))

    def list_tasks(self, *, state: str | None = None, limit: int = 50) -> dict:
        cap = max(1, min(int(limit), 200))
        if state:
            if state not in STATES:
                raise StoreError("STATE", "unknown state filter %r" % state)
            rows = self.db.execute(
                "SELECT * FROM tasks WHERE state = ? ORDER BY received_at DESC LIMIT ?",
                (state, cap)).fetchall()
        else:
            rows = self.db.execute(
                "SELECT * FROM tasks ORDER BY received_at DESC LIMIT ?", (cap,)).fetchall()
        counts = {name: 0 for name in STATES}
        for row in self.db.execute("SELECT state, COUNT(*) AS n FROM tasks GROUP BY state"):
            counts[row["state"]] = row["n"]
        return {"tasks": [self.view(row) for row in rows], "counts": counts,
                "returned": len(rows)}

    def stats(self) -> dict:
        counts = {name: 0 for name in STATES}
        for row in self.db.execute("SELECT state, COUNT(*) AS n FROM tasks GROUP BY state"):
            counts[row["state"]] = row["n"]
        return {"counts": counts, "rejected_files": self.db.execute(
            "SELECT COUNT(*) FROM rejects").fetchone()[0]}


def open_store(db_path: Path) -> TaskStore:
    return TaskStore(Path(db_path))


def atomic_write_text(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with open(temp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    os.replace(temp, path)
    return path


def write_json(path: Path, payload) -> Path:
    return atomic_write_text(Path(path),
                             json.dumps(payload, ensure_ascii=False, indent=2,
                                        sort_keys=True) + "\n")
