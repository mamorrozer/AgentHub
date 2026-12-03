"""Native Codex session registry: task <-> thread, workspaces, resume rules.

What has to be true for resume to be safe:

* one session key owns exactly one native thread id;
* the thread is bound to exactly one workspace (the app-server and CLI both
  remember the thread's cwd - resuming into a different directory silently
  mixes two tasks' files);
* two live attempts cannot share a session key;
* a failure of unknown outcome leaves the mapping ``UNCERTAIN`` instead of
  guessing, so the next attempt cannot fork the history.

The store is SQLite with WAL and immediate transactions.  It contains
identifiers only - no prompts, no transcripts, no credentials.
"""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .errors import CodexError

SCHEMA = "agenthub.codex.sessions/1"
STATES = ("NEW", "RUNNING", "OK", "FAILED", "UNCERTAIN")

_DDL = (
    "CREATE TABLE IF NOT EXISTS sessions("
    " project TEXT NOT NULL, session_key TEXT NOT NULL,"
    " backend TEXT, thread_id TEXT, workspace TEXT, model TEXT, effort TEXT,"
    " state TEXT NOT NULL DEFAULT 'NEW', turns INTEGER NOT NULL DEFAULT 0,"
    " created_at TEXT NOT NULL, updated_at TEXT NOT NULL,"
    " PRIMARY KEY(project, session_key))",
    "CREATE TABLE IF NOT EXISTS locks("
    " project TEXT NOT NULL, session_key TEXT NOT NULL, state TEXT NOT NULL,"
    " PRIMARY KEY(project, session_key))",
)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _key_digest(value):
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


class SessionStore:
    def __init__(self, path, *, project="agenthub"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.project = str(project)
        with closing(self._connect()) as connection:
            for statement in _DDL:
                connection.execute(statement)

    def _connect(self):
        connection = sqlite3.connect(str(self.path), timeout=10, isolation_level=None)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        return connection

    # ------------------------------------------------------------------ claim
    def claim(self, session_key, mode, *, backend=None, workspace=None):
        """Reserve one session.  ``mode`` is ``new`` or ``resume``."""
        if mode not in ("new", "resume"):
            raise CodexError("SESSION_MODE_INVALID", str(mode))
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT thread_id, workspace, state FROM sessions"
                    " WHERE project=? AND session_key=?", (self.project, session_key),
                ).fetchone()
                if connection.execute(
                    "SELECT 1 FROM locks WHERE project=? AND session_key=?",
                    (self.project, session_key),
                ).fetchone():
                    raise CodexError("SESSION_LOCKED", "session %s is already claimed" % session_key)
                if mode == "new" and row:
                    raise CodexError("SESSION_ALREADY_EXISTS",
                                     "session %s already has a native thread" % session_key)
                if mode == "resume":
                    if not row or not row[0]:
                        raise CodexError("SESSION_MAPPING_MISSING",
                                         "no native thread recorded for %s" % session_key)
                    if workspace and row[1] and Path(row[1]).resolve() != Path(workspace).resolve():
                        raise CodexError("SESSION_WORKSPACE_MISMATCH",
                                         "thread %s is bound to another workspace" % row[0],
                                         evidence={"bound": row[1], "requested": str(workspace)})
                connection.execute(
                    "INSERT INTO locks VALUES(?,?, 'CLAIMED')", (self.project, session_key)
                )
                connection.execute("COMMIT")
                return {"thread_id": row[0] if row else None,
                        "workspace": row[1] if row else None,
                        "state": row[2] if row else "NEW"}
            except Exception:
                connection.execute("ROLLBACK")
                raise

    def attach(self, session_key, thread_id, *, backend, workspace, model=None,
               effort=None, release=True):
        """Bind a session key to its native thread (idempotent on the same id)."""
        if not thread_id:
            raise CodexError("SESSION_THREAD_MISSING", "thread id is required")
        stamp = _now()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT thread_id FROM sessions WHERE project=? AND session_key=?",
                (self.project, session_key),
            ).fetchone()
            if existing and existing[0] and existing[0] != str(thread_id):
                connection.execute("ROLLBACK")
                raise CodexError("SESSION_THREAD_CONFLICT",
                                 "session already bound to another thread",
                                 evidence={"existing": existing[0], "new": str(thread_id)})
            connection.execute(
                "INSERT INTO sessions(project, session_key, backend, thread_id, workspace,"
                " model, effort, state, turns, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?, 'RUNNING', 0, ?, ?)"
                " ON CONFLICT(project, session_key) DO UPDATE SET"
                " backend=excluded.backend, thread_id=excluded.thread_id,"
                " workspace=excluded.workspace, model=excluded.model,"
                " effort=excluded.effort, state='RUNNING', updated_at=excluded.updated_at",
                (self.project, session_key, backend, str(thread_id), str(workspace),
                 model, effort, stamp, stamp),
            )
            if release:
                connection.execute(
                    "DELETE FROM locks WHERE project=? AND session_key=?",
                    (self.project, session_key),
                )
            connection.execute("COMMIT")
        return {"session_key": session_key, "thread_id": str(thread_id),
                "fingerprint": _key_digest(str(thread_id))[:16]}

    def finish(self, session_key, state="OK", *, turn_completed=False):
        if state not in STATES:
            raise CodexError("SESSION_STATE_INVALID", str(state))
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "UPDATE sessions SET state=?, turns=turns+?, updated_at=?"
                " WHERE project=? AND session_key=?",
                (state, 1 if turn_completed else 0, _now(), self.project, session_key),
            )
            connection.execute(
                "DELETE FROM locks WHERE project=? AND session_key=?",
                (self.project, session_key),
            )
            connection.execute("COMMIT")

    def mark_uncertain(self, session_key):
        stamp = _now()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "INSERT INTO sessions(project, session_key, state, created_at, updated_at)"
                " VALUES(?,?, 'UNCERTAIN', ?, ?)"
                " ON CONFLICT(project, session_key) DO UPDATE SET"
                " state='UNCERTAIN', updated_at=excluded.updated_at",
                (self.project, session_key, stamp, stamp),
            )
            connection.execute(
                "UPDATE locks SET state='UNCERTAIN' WHERE project=? AND session_key=?",
                (self.project, session_key),
            )
            connection.execute("COMMIT")

    def release(self, session_key):
        with closing(self._connect()) as connection:
            connection.execute(
                "DELETE FROM locks WHERE project=? AND session_key=? AND state='CLAIMED'",
                (self.project, session_key),
            )

    def get(self, session_key):
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT backend, thread_id, workspace, model, effort, state, turns"
                " FROM sessions WHERE project=? AND session_key=?",
                (self.project, session_key),
            ).fetchone()
        if not row:
            return None
        return {"backend": row[0], "thread_id": row[1], "workspace": row[2],
                "model": row[3], "effort": row[4], "state": row[5], "turns": row[6]}

    def sessions(self):
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT session_key, thread_id, workspace, state, turns"
                " FROM sessions WHERE project=? ORDER BY created_at", (self.project,),
            ).fetchall()
        return [{"session_key": row[0], "thread_id": row[1], "workspace": row[2],
                 "state": row[3], "turns": row[4]} for row in rows]

    def all_workspaces(self):
        return [entry["workspace"] for entry in self.sessions() if entry["workspace"]]


def workspace_for(store, session_key, *, root, subdir="sessions"):
    """Allocate a dedicated workspace for one session key.

    The directory is derived from the key digest, so two keys never share a
    directory and the same key always gets the same one.  Collisions between
    already recorded sessions are checked by :func:`assert_parallel_safe`.
    """
    path = Path(root) / subdir / _key_digest(session_key)[:24] / "work"
    path.mkdir(parents=True, exist_ok=True)
    return path


def assert_parallel_safe(store, keys):
    """Refuse two keys that resolve to the same workspace."""
    resolved = {}
    for key in keys:
        entry = store.get(key)
        workspace = (entry or {}).get("workspace")
        if not workspace:
            continue
        canonical = str(Path(workspace).resolve())
        if canonical in resolved and resolved[canonical] != key:
            raise CodexError("SESSION_WORKSPACE_COLLISION",
                             "sessions %s and %s share a workspace" % (resolved[canonical], key))
        resolved[canonical] = key
    return True
