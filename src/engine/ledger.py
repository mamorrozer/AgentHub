"""Local dispatch ledger and state machine (sqlite3, standard library only).

Dispatcher v0.2.1 (D02 fix) changes versus v0.2:
  * every run has a globally unique ``run_id`` (uuid4);
  * ``transition_by_run`` updates ONE run by run_id with an atomic compare-and-
    swap on the expected old state, so historical runs are never overwritten;
  * ``transition`` remains a convenience wrapper that resolves the latest run
    for a task_id and delegates to the CAS-by-run_id implementation;
  * ``reserve`` is an atomic BEGIN IMMEDIATE reservation and detects an
    idempotency-key reuse whose plan / prompt / model / budget fingerprint
    differs (D04: prompt_sha256 is part of the semantic fingerprint);
  * ``acquire_launch`` atomically grants exactly ONE launch right per run by
    CAS on RESERVED -> STARTED, so an external process is never started twice;
  * every state change records run_id, expected old state and evidence in the
    event detail;
  * ``has_pending`` checks ALL runs of a task, not just the newest one.

Only dispatch evidence is recorded here. Gateway state remains authoritative.
UNCERTAIN is a dead-end unless a human explicitly reconciles it; there is never
an automatic replay.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
import uuid
from datetime import datetime, timezone

from adapters.base import redact

ALLOWED = {
    "PLANNED": {"RESERVED"},
    "RESERVED": {"STARTED", "UNCERTAIN", "ABANDONED"},
    "STARTED": {"RUNNING", "UNCERTAIN", "ABANDONED"},
    "RUNNING": {"COMPLETED", "UNCERTAIN", "ABANDONED"},
    "COMPLETED": {"RECONCILED", "UNCERTAIN"},
    "UNCERTAIN": {"MANUAL_RECONCILE"},          # never auto back to STARTED
    "MANUAL_RECONCILE": {"RECONCILED", "ABANDONED"},
    "RECONCILED": set(),
    "ABANDONED": set(),
}

# A reservation stays pending until it is RECONCILED or ABANDONED.
PENDING_STATES = {
    "RESERVED", "STARTED", "RUNNING", "COMPLETED", "UNCERTAIN", "MANUAL_RECONCILE",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL UNIQUE,
  task_id TEXT NOT NULL,
  idempotency_key TEXT NOT NULL UNIQUE,
  state TEXT NOT NULL,
  agent_id TEXT,
  claim_epoch TEXT,
  adapter_id TEXT,
  execution_mode TEXT,
  route_level TEXT,
  model_id TEXT,
  session_id TEXT,
  max_launches INTEGER,
  launch_count INTEGER DEFAULT 0,
  timeout_seconds INTEGER,
  start_ts TEXT,
  end_ts TEXT,
  exit_code INTEGER,
  input_chars INTEGER DEFAULT 0,
  output_chars INTEGER DEFAULT 0,
  provider_usage TEXT,
  usage_status TEXT DEFAULT 'UNKNOWN',
  retry_visibility TEXT,
  plan_sha256 TEXT,
  prompt_sha256 TEXT,
  budget_sha256 TEXT,
  result_sha256 TEXT,
  evidence_path TEXT,
  dispatch_status TEXT,
  error_code TEXT,
  error_summary TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT,
  task_id TEXT NOT NULL,
  from_state TEXT,
  to_state TEXT NOT NULL,
  detail TEXT,
  ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runs_task ON runs(task_id);
CREATE INDEX IF NOT EXISTS idx_runs_run_id ON runs(run_id);
CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id);
CREATE INDEX IF NOT EXISTS idx_events_run_id ON events(run_id);
"""


class LedgerError(ValueError):
    pass


class ReservationError(LedgerError):
    """A task_id already has an unresolved reservation."""


class IdempotencyConflictError(LedgerError):
    """Same key reused with a different plan / prompt / model / budget."""


class StateError(LedgerError):
    """Illegal state transition or failed compare-and-swap."""


class UncertainReplayError(LedgerError):
    """Dispatch attempted while the task is UNCERTAIN (auto replay forbidden)."""


def _now():
    return datetime.now(timezone.utc).isoformat()


def _new_run_id():
    return "run-" + uuid.uuid4().hex


def budget_fingerprint(budget):
    """Stable fingerprint of the budget portion of an idempotent reservation."""
    if budget is None:
        return None
    raw = json.dumps(budget, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def connect(path):
    # timeout gives concurrent writers a chance under BEGIN IMMEDIATE.
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(path):
    """Create a brand new schema. Does not copy any v0.1 / v0.2 state.

    Two schedulers may initialise the same fresh file at the same time.  SQLite
    can transiently answer ``readonly database`` / ``database is locked`` while
    the other creator holds the file, so the idempotent DDL is retried briefly
    instead of failing the whole run.
    """
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    last = None
    for attempt in range(8):
        conn = None
        try:
            conn = connect(path)
            conn.executescript(_SCHEMA)
            # v0.2.3 adds execution_mode; CREATE TABLE IF NOT EXISTS cannot add it
            # to an older database, so migrate explicitly (additive only).
            columns = [row[1] for row in conn.execute("PRAGMA table_info(runs)").fetchall()]
            if "execution_mode" not in columns:
                conn.execute("ALTER TABLE runs ADD COLUMN execution_mode TEXT")
            conn.commit()
            return path
        except sqlite3.OperationalError as exc:
            last = exc
            if "readonly" not in str(exc) and "locked" not in str(exc):
                raise
            time.sleep(0.05 * (attempt + 1))
        finally:
            if conn is not None:
                conn.close()
    raise last


def idempotency_key(task_id, agent_id, claim_epoch, adapter_id):
    raw = "|".join(str(x) for x in (task_id, agent_id, claim_epoch, adapter_id))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _row_to_dict(row):
    return dict(row) if row is not None else None


def get_run(conn, task_id):
    """Most recent run for a task (read-only convenience view)."""
    row = conn.execute(
        "SELECT * FROM runs WHERE task_id=? ORDER BY id DESC LIMIT 1", (task_id,)
    ).fetchone()
    return _row_to_dict(row)


def get_run_by_run_id(conn, run_id):
    row = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    return _row_to_dict(row)


def get_run_by_key(conn, key):
    row = conn.execute("SELECT * FROM runs WHERE idempotency_key=?", (key,)).fetchone()
    return _row_to_dict(row)


def has_pending(conn, task_id):
    """True if ANY run of this task is still in a pending state."""
    placeholders = ",".join("?" for _ in PENDING_STATES)
    row = conn.execute(
        "SELECT 1 FROM runs WHERE task_id=? AND state IN (%s) LIMIT 1" % placeholders,
        (task_id, *PENDING_STATES),
    ).fetchone()
    return bool(row)


def count_runs(conn, task_id):
    """Number of prior dispatch attempts for one task (used as attempt epoch)."""
    row = conn.execute(
        "SELECT COUNT(*) FROM runs WHERE task_id=?", (task_id,)
    ).fetchone()
    return int(row[0] if row is not None else 0)


def assert_dispatch_allowed(conn, task_id):
    """Block any dispatch while a task is UNCERTAIN / MANUAL_RECONCILE."""
    row = get_run(conn, task_id)
    if row and row["state"] in ("UNCERTAIN", "MANUAL_RECONCILE"):
        raise UncertainReplayError(
            "task %s is %s; automatic replay is forbidden, manual reconcile required"
            % (task_id, row["state"])
        )
    return row


def reserve(conn, task_id, agent_id, claim_epoch, adapter_id, route_level=None,
            model_id=None, session_id=None, max_launches=1, timeout_seconds=None,
            plan_sha256=None, prompt_sha256=None, budget=None, budget_sha256=None,
            execution_mode=None, run_id=None):
    """Atomically create the single pending reservation for a task.

    * Using BEGIN IMMEDIATE serialises concurrent reservation attempts so only
      one caller can win a given task.
    * Repeating the *identical* idempotent call (same key AND same plan/prompt/
      model/budget fingerprint) returns the existing reservation.
    * The same key with a DIFFERENT plan / prompt / model / budget fingerprint
      is a conflict and must never be silently reused. Returning an existing
      run never grants a new launch right (see ``acquire_launch``).
    """
    if budget_sha256 is None:
        budget_sha256 = budget_fingerprint(budget)
    key = idempotency_key(task_id, agent_id, claim_epoch, adapter_id)

    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = get_run_by_key(conn, key)
        if existing:
            differing = []
            if (existing.get("plan_sha256") or None) != (plan_sha256 or None):
                differing.append("plan")
            if (existing.get("prompt_sha256") or None) != (prompt_sha256 or None):
                differing.append("prompt")
            if (existing.get("model_id") or None) != (model_id or None):
                differing.append("model")
            if (existing.get("budget_sha256") or None) != (budget_sha256 or None):
                differing.append("budget")
            if differing:
                raise IdempotencyConflictError(
                    "idempotency key %s reused with different %s; refusing silent reuse"
                    % (key[:12], ", ".join(differing))
                )
            conn.commit()
            return existing

        if has_pending(conn, task_id):
            raise ReservationError(
                "task %s already has a pending reservation; no second dispatch" % task_id
            )

        run_id = run_id or _new_run_id()
        ts = _now()
        conn.execute(
            """INSERT INTO runs
               (run_id, task_id, idempotency_key, state, agent_id, claim_epoch,
                adapter_id, execution_mode, route_level, model_id, session_id, max_launches,
                launch_count, timeout_seconds, usage_status, dispatch_status,
                plan_sha256, prompt_sha256, budget_sha256, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, task_id, key, "RESERVED", agent_id, str(claim_epoch), adapter_id,
             execution_mode, route_level, model_id, session_id, 1, 0, timeout_seconds,
             "UNKNOWN", "RESERVED", plan_sha256, prompt_sha256, budget_sha256, ts, ts),
        )
        detail = json.dumps({
            "run_id": run_id, "expected_from": None, "to_state": "RESERVED",
            "idempotency_key": key[:12], "claim_epoch": str(claim_epoch),
            "execution_mode": execution_mode,
            "plan_sha256": plan_sha256, "prompt_sha256": prompt_sha256,
            "budget_sha256": budget_sha256,
            "evidence": "atomic_reservation_created",
        }, ensure_ascii=False, sort_keys=True)
        conn.execute(
            "INSERT INTO events (run_id, task_id, from_state, to_state, detail, ts) "
            "VALUES (?,?,?,?,?,?)",
            (run_id, task_id, None, "RESERVED", detail, ts),
        )
        conn.commit()
        return get_run_by_run_id(conn, run_id)
    except Exception:
        conn.rollback()
        raise


def _apply_transition(conn, run_id, to_state, fields=None, detail="", expected_from=None,
                      evidence=None):
    """Atomic CAS update of exactly one run, identified by its unique run_id."""
    if to_state not in ALLOWED:
        raise StateError("unknown state: %s" % to_state)
    row = get_run_by_run_id(conn, run_id)
    if not row:
        raise StateError("no ledger row for run %s" % run_id)
    current = row["state"]
    if expected_from is not None and current != expected_from:
        raise StateError(
            "CAS mismatch for run %s: expected state=%s, actual=%s"
            % (run_id, expected_from, current)
        )
    if to_state not in ALLOWED[current]:
        raise StateError("illegal transition %s -> %s" % (current, to_state))

    ts = _now()
    fields = dict(fields or {})
    allowed_fields = {
        "model_id", "session_id", "launch_count", "exit_code", "input_chars",
        "output_chars", "provider_usage", "usage_status", "retry_visibility",
        "start_ts", "end_ts", "error_code", "error_summary", "dispatch_status",
        "plan_sha256", "prompt_sha256", "result_sha256", "evidence_path",
        "execution_mode",
    }
    updates, values = [], []
    for key, value in fields.items():
        if key not in allowed_fields:
            raise StateError("field not updatable: %s" % key)
        if key == "provider_usage" and value is not None:
            value = json.dumps(redact(value), ensure_ascii=False, sort_keys=True)
        if key == "error_summary" and value is not None:
            value = redact(value)
        updates.append("%s=?" % key)
        values.append(value)
    updates.append("state=?")
    values.append(to_state)
    updates.append("updated_at=?")
    values.append(ts)
    # WHERE run_id=? AND state=?  -> atomic CAS, affects only this one run.
    values.append(run_id)
    values.append(current)
    cur = conn.execute(
        "UPDATE runs SET %s WHERE run_id=? AND state=?" % ",".join(updates), values
    )
    if cur.rowcount != 1:
        raise StateError(
            "CAS update for run %s affected %d rows" % (run_id, cur.rowcount)
        )
    event_detail = json.dumps({
        "run_id": run_id,
        "expected_from": expected_from if expected_from is not None else current,
        "from_state": current,
        "to_state": to_state,
        "detail": redact(detail),
        "evidence": redact(evidence),
    }, ensure_ascii=False, sort_keys=True, default=str)
    conn.execute(
        "INSERT INTO events (run_id, task_id, from_state, to_state, detail, ts) "
        "VALUES (?,?,?,?,?,?)",
        (run_id, row["task_id"], current, to_state, event_detail, ts),
    )
    conn.commit()
    return get_run_by_run_id(conn, run_id)


def transition_by_run(conn, run_id, to_state, fields=None, detail="", expected_from=None,
                      evidence=None):
    """Public CAS-by-run_id API. ``expected_from`` is the compare value."""
    return _apply_transition(conn, run_id, to_state, fields, detail, expected_from, evidence)


def transition(conn, task_id, to_state, fields=None, detail="", expected_from=None,
               evidence=None):
    """Backward-compatible wrapper: resolve latest run, then CAS by run_id."""
    row = get_run(conn, task_id)
    if not row:
        raise StateError("no ledger row for task %s" % task_id)
    return _apply_transition(conn, row["run_id"], to_state, fields, detail, expected_from,
                             evidence)


def acquire_launch(conn, run_id, *, expected_from="RESERVED", evidence=None):
    """Atomically grant ONE external-process launch right for this run.

    Returns the updated run. Raises StateError when the compare-and-swap fails,
    when the run already launched, or when the launch cap is exhausted. A
    duplicate reservation therefore cannot trigger a second external process.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = get_run_by_run_id(conn, run_id)
        if not row:
            raise StateError("no ledger row for run %s" % run_id)
        if row["state"] != expected_from:
            raise StateError(
                "CAS mismatch for run %s: expected state=%s, actual=%s"
                % (run_id, expected_from, row["state"])
            )
        launched = int(row["launch_count"] or 0)
        cap = int(row["max_launches"] or 1)
        if launched >= cap:
            raise StateError(
                "launch cap reached for run %s: launch_count=%d max_launches=%d"
                % (run_id, launched, cap)
            )
        updated = _apply_transition(
            conn, run_id, "STARTED", {"launch_count": launched + 1},
            "external launch right acquired", expected_from,
            evidence if evidence is not None else {
                "run_id": run_id, "expected_from": expected_from,
                "launch_count_before": launched, "launch_count_after": launched + 1,
                "evidence": "atomic_cas_before_external_process",
            },
        )
        return updated
    except Exception:
        conn.rollback()
        raise


def events(conn, task_id=None, run_id=None):
    if run_id is not None:
        rows = conn.execute(
            "SELECT * FROM events WHERE run_id=? ORDER BY id", (run_id,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM events WHERE task_id=? ORDER BY id", (task_id,)
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def all_runs(conn):
    rows = conn.execute("SELECT * FROM runs ORDER BY id").fetchall()
    return [_row_to_dict(r) for r in rows]
