# -*- coding: utf-8 -*-
"""Read-only execution-history queries for AE03 (contract owner: AE04).

Everything here is a *read*.  The ledger is opened ``mode=ro`` with
``PRAGMA query_only=1`` (through :func:`n02_ledger.open_read_only`), and no
function here writes to the ledger.

Three answers are kept strictly apart, because conflating them was the original
bug this task exists to remove:

``current``      what the task row says right now (the state machine's truth);
``history``      the append-only attempts/approvals/events of that task;
``unknown``      the list of fields that were never recorded (value is the
                 string ``"UNKNOWN"`` -- never the version of the process that
                 happens to be reading).

A legacy ledger (no history tables) is not an error: every call still returns
the current state and reports ``history_state = "LEGACY_NO_HISTORY"``.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from . import n02_ledger

SCHEMA = "agenthub.taskcenter.history/1"
UNKNOWN = "UNKNOWN"

IDENTITY_FIELDS = ("runtime_version", "build_id", "source_digest", "adapter_id",
                   "adapter_version", "environment_class")
ATTEMPT_FIELDS = IDENTITY_FIELDS + (
    "attempt_id", "ordinal", "attempt_kind", "retry_of", "state", "outcome",
    "identity_source", "source_file_count", "environment_source",
    "environment_detail", "execution_mode", "route_level", "install_id",
    "approval_id", "approval_digest", "input_digest", "policy_digest",
    "plan_id", "plan_sha256", "started_at", "ended_at", "duration_ms",
    "controller_status", "failure_code", "failure_summary", "stop_reason",
    "artifact_count", "acceptance_verdict", "created_at", "updated_at",
)
DIFF_FIELDS = ("runtime_version", "build_id", "source_digest", "adapter_id",
               "adapter_version", "environment_class", "environment_source",
               "execution_mode", "plan_sha256", "outcome", "duration_ms",
               "artifact_count", "acceptance_verdict", "failure_code",
               "controller_status")


class HistoryError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def _envelope(ok: bool, **payload) -> dict:
    doc = {"schema": SCHEMA, "read_only": True, "ok": ok}
    doc.update(payload)
    return doc


def _fail(code: str, detail: str) -> dict:
    return _envelope(False, code=code, detail=detail)


def _tables(conn) -> set:
    return {str(row[0]) for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(conn, table: str) -> set:
    try:
        return {str(row[1]) for row in conn.execute("PRAGMA table_info(%s)" % table)}
    except sqlite3.Error:
        return set()


def _pick(row: dict, name: str, fallback=UNKNOWN):
    if name not in row:
        return fallback
    value = row[name]
    return fallback if value is None else value


def _loads(value, fallback=None):
    return n02_ledger._loads(value, fallback)


def _open(source):
    if source.ledger is None or not Path(source.ledger).is_file():
        return None, "no-ledger"
    try:
        return n02_ledger.open_read_only(Path(source.ledger))
    except n02_ledger.LedgerError as exc:
        # ``LEDGER_CORRUPT`` is preserved as its own code: a consumer must be
        # able to tell "the bytes are damaged" from "a writer holds the lock".
        raise HistoryError(exc.code or "LEDGER_UNAVAILABLE", str(exc))


def _read(source, task_id: str, builder):
    try:
        conn, mode = _open(source)
    except HistoryError as exc:
        return _fail(exc.code, exc.message)
    if conn is None:
        return _fail("NO_LEDGER", "账本不存在")
    try:
        return builder(conn, mode)
    finally:
        conn.close()


def _task_row(conn, task_id: str):
    row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
    return dict(row) if row is not None else None


def _attempt_rows(conn, task_id: str):
    if "attempts" not in _tables(conn):
        return None
    rows = [dict(row) for row in conn.execute(
        "SELECT * FROM attempts WHERE task_id = ? ORDER BY ordinal", (task_id,))]
    return rows


# --------------------------------------------------------------- capabilities
def capabilities(source) -> dict:
    """Cheap availability probe AE03 can call before rendering a history tab."""
    try:
        conn, mode = _open(source)
    except HistoryError as exc:
        return _fail(exc.code, exc.message)
    if conn is None:
        return _fail("NO_LEDGER", "账本不存在")
    try:
        tables = _tables(conn)
        version = 0
        try:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
        except sqlite3.Error:
            version = 0
        has_tasks = "tasks" in tables
        has_history = "attempts" in tables
        history_state = "AVAILABLE" if has_history else "LEGACY_NO_HISTORY"
        if not has_tasks:
            history_state = "NOT_N02_LEDGER"
        return _envelope(
            True,
            history_state=history_state,
            ledger_schema_version=version,
            history_tables={name: name in tables for name in
                            ("attempts", "approvals", "attempt_artifacts",
                             "attempt_acceptance", "ledger_meta")},
            open_mode=mode,
            unknown_fields=[] if has_history else list(IDENTITY_FIELDS + (
                "attempt_id", "outcome", "failure_code", "failure_summary")),
        )
    finally:
        conn.close()


# ------------------------------------------------------------- current state
def _controller_job(conn, row):
    if "controller_jobs" not in _tables(conn):
        return {}
    job = conn.execute("SELECT digest,cancelled FROM controller_jobs WHERE task_id=?",
                       (row["task_id"],)).fetchone()
    if not job:
        return {}
    state = row["state"]
    if job[0] != row["approval_digest"]:
        state = "BINDING_MISMATCH"
    elif state == "APPROVED":
        state = "QUEUED"
    elif job[1] and (state == "REJECTED" or (state == "FAILED" and
                        row["controller_status"] == "STOPPED_BEFORE_LAUNCH")):
        state = "CANCELLED"
    return {"job": {"job_id": row["task_id"], "state": state,
                    "cancel_requested": bool(job[1])}}


def current_state(source, task_id: str) -> dict:
    def build(conn, mode):
        row = _task_row(conn, task_id)
        if row is None:
            return _fail("NOT_FOUND", "账本中没有该任务：%s" % task_id)
        return _envelope(
            True, task_id=task_id, open_mode=mode,
            current={
                **_controller_job(conn, row),
                "state": row.get("state"),
                "result_status": row.get("result_status"),
                "controller_status": row.get("controller_status"),
                "execution_started_at": row.get("execution_started_at"),
                "execution_finished_at": row.get("execution_finished_at"),
                "attempt_count": row.get("attempt_count"),
                "current_attempt_id": row.get("current_attempt_id"),
                "approval_digest": row.get("approval_digest"),
                "approved_by": row.get("approved_by"),
                "approved_at": row.get("approved_at"),
                "last_error": row.get("last_error"),
                "identity": {name: _pick(row, name) for name in IDENTITY_FIELDS},
            },
            current_identity_source="RECORDED" if row.get("current_attempt_id")
            else "NOT_RECORDED",
        )
    return _read(source, task_id, build)


# ------------------------------------------------------------------ attempts
def _attempt_view(row: dict) -> dict:
    view = {name: row.get(name, UNKNOWN) for name in ATTEMPT_FIELDS}
    for name in ("source_file_count", "install_id", "environment_detail",
                 "route_level", "client_version"):
        if name in row:
            view[name] = row[name]
    for name in ATTEMPT_FIELDS:
        if view.get(name) is None and name not in ("ended_at", "duration_ms",
                                                  "failure_code", "failure_summary",
                                                  "stop_reason", "plan_id",
                                                  "plan_sha256", "approval_id"):
            view[name] = UNKNOWN
    view["artifacts"] = [dict(item) for item in row.get("_artifacts") or []]
    view["acceptance"] = row.get("_acceptance")
    return view


def attempts(source, task_id: str) -> dict:
    def build(conn, mode):
        row = _task_row(conn, task_id)
        if row is None:
            return _fail("NOT_FOUND", "账本中没有该任务：%s" % task_id)
        rows = _attempt_rows(conn, task_id)
        if rows is None:
            return _envelope(True, task_id=task_id, open_mode=mode,
                             history_state="LEGACY_NO_HISTORY", attempts=[],
                             unknown_fields=list(IDENTITY_FIELDS),
                             note="该账本尚无历史表；早期执行的身份事实保持 UNKNOWN")
        for item in rows:
            item["_artifacts"] = [dict(a) for a in conn.execute(
                "SELECT step_id, name, sha256, size, rel_path, created_at "
                "FROM attempt_artifacts WHERE attempt_id = ? ORDER BY step_id, name",
                (item["attempt_id"],))] if "attempt_artifacts" in _tables(conn) else []
            item["_acceptance"] = None
            if "attempt_acceptance" in _tables(conn):
                acc = conn.execute(
                    "SELECT * FROM attempt_acceptance WHERE attempt_id = ?",
                    (item["attempt_id"],)).fetchone()
                if acc is not None:
                    doc = dict(acc)
                    for key in ("criteria", "checks", "rejection"):
                        doc[key] = _loads(doc.get(key))
                    item["_acceptance"] = doc
        return _envelope(True, task_id=task_id, open_mode=mode,
                         history_state="AVAILABLE",
                         attempts=[_attempt_view(item) for item in rows],
                         unknown_fields=[])
    return _read(source, task_id, build)


def attempt(source, attempt_id: str) -> dict:
    def build(conn, mode):
        if "attempts" not in _tables(conn):
            return _fail("LEGACY_NO_HISTORY", "该账本尚无历史表")
        row = conn.execute("SELECT * FROM attempts WHERE attempt_id = ?",
                           (attempt_id,)).fetchone()
        if row is None:
            return _fail("NOT_FOUND", "没有该执行尝试：%s" % attempt_id)
        item = dict(row)
        item["_artifacts"] = [dict(a) for a in conn.execute(
            "SELECT step_id, name, sha256, size, rel_path, created_at "
            "FROM attempt_artifacts WHERE attempt_id = ? ORDER BY step_id, name",
            (attempt_id,))] if "attempt_artifacts" in _tables(conn) else []
        item["_acceptance"] = None
        if "attempt_acceptance" in _tables(conn):
            acc = conn.execute("SELECT * FROM attempt_acceptance WHERE attempt_id = ?",
                               (attempt_id,)).fetchone()
            if acc is not None:
                doc = dict(acc)
                for key in ("criteria", "checks", "rejection"):
                    doc[key] = _loads(doc.get(key))
                item["_acceptance"] = doc
        return _envelope(True, open_mode=mode, attempt=_attempt_view(item))
    try:
        conn, mode = _open(source)
    except HistoryError as exc:
        return _fail(exc.code, exc.message)
    if conn is None:
        return _fail("NO_LEDGER", "账本不存在")
    try:
        return build(conn, mode)
    finally:
        conn.close()


# ----------------------------------------------------------------- approvals
def approvals(source, task_id: str) -> dict:
    def build(conn, mode):
        if _task_row(conn, task_id) is None:
            return _fail("NOT_FOUND", "账本中没有该任务：%s" % task_id)
        if "approvals" not in _tables(conn):
            row = _task_row(conn, task_id) or {}
            legacy = None
            if row.get("approval_digest"):
                legacy = {"decision": row.get("state") == "INVALIDATED"
                          and "INVALIDATED" or "GRANTED",
                          "approved_by": row.get("approved_by"),
                          "approval_digest": row.get("approval_digest"),
                          "expires_at": row.get("approval_expires_at"),
                          "at": row.get("approved_at"),
                          "source": "LEGACY_TASK_ROW"}
            return _envelope(True, task_id=task_id, open_mode=mode,
                             history_state="LEGACY_NO_HISTORY",
                             approvals=[legacy] if legacy else [],
                             unknown_fields=[] if legacy else ["approval_history"])
        items = []
        for row in conn.execute(
                "SELECT * FROM approvals WHERE task_id = ? ORDER BY at, approval_id",
                (task_id,)):
            doc = dict(row)
            doc["source"] = "APPROVALS_HISTORY"
            items.append(doc)
        return _envelope(True, task_id=task_id, open_mode=mode,
                         history_state="AVAILABLE", approvals=items,
                         unknown_fields=[])
    return _read(source, task_id, build)


# ------------------------------------------------------------------- timeline
def timeline(source, task_id: str, limit: int = 200) -> dict:
    def build(conn, mode):
        if _task_row(conn, task_id) is None:
            return _fail("NOT_FOUND", "账本中没有该任务：%s" % task_id)
        if "events" not in _tables(conn):
            return _envelope(True, task_id=task_id, open_mode=mode, events=[],
                             returned=0, history_state="LEGACY_NO_HISTORY",
                             unknown_fields=["events"] + list(IDENTITY_FIELDS),
                             note="该账本没有 events 表；生命周期事件不可追溯")
        columns = _columns(conn, "events")
        cap = max(1, min(int(limit), 500))
        fields = ["event_id", "at", "actor", "action", "state", "detail"]
        for name in ("attempt_id", "seq", "lifecycle"):
            if name in columns:
                fields.append(name)
        rows = [dict(row) for row in conn.execute(
            "SELECT %s FROM events WHERE task_id = ? ORDER BY event_id LIMIT ?"
            % ",".join(fields), (task_id, cap))]
        items = []
        for index, row in enumerate(rows, 1):
            doc = dict(row)
            doc["detail"] = _loads(doc.get("detail"))
            doc["seq"] = doc.get("seq") or index
            doc["attempt_id"] = doc.get("attempt_id")
            doc["lifecycle"] = doc.get("lifecycle") or _lifecycle_of(doc.get("action"))
            items.append(doc)
        return _envelope(True, task_id=task_id, open_mode=mode,
                         events=items, returned=len(items),
                         history_state="AVAILABLE" if "attempts" in _tables(conn)
                         else "LEGACY_NO_HISTORY",
                         unknown_fields=[] if "attempts" in _tables(conn)
                         else ["attempt_id"] + list(IDENTITY_FIELDS))
    return _read(source, task_id, build)


_LIFECYCLE = {
    "receive_draft": "TASK_CREATED",
    "duplicate_draft": "DUPLICATE_SUPPRESSED",
    "approve": "APPROVAL_GRANTED",
    "approval_refused": "APPROVAL_REFUSED",
    "approval_invalidated": "APPROVAL_INVALIDATED",
    "reject": "TASK_REJECTED",
    "execute_start": "EXECUTION_STARTED",
    "plan_attached": "PLAN_ATTACHED",
    "execute_finish": "EXECUTION_FINISHED",
    "execution_uncertain": "EXECUTION_UNCERTAIN",
    "repair_start": "RETRY_STARTED",
    "task_cancelled": "TASK_CANCELLED",
    "result_published": "RESULT_PUBLISHED",
}


def _lifecycle_of(action) -> str:
    return _LIFECYCLE.get(str(action or ""), "OTHER")


# ------------------------------------------------------------------- failure
def failure(source, task_id: str) -> dict:
    """Why the latest execution failed -- recorded value or explicit UNKNOWN."""
    def build(conn, mode):
        row = _task_row(conn, task_id)
        if row is None:
            return _fail("NOT_FOUND", "账本中没有该任务：%s" % task_id)
        attempts_rows = _attempt_rows(conn, task_id) or []
        latest = attempts_rows[-1] if attempts_rows else None
        result = {"code": UNKNOWN, "summary": UNKNOWN, "source": "NOT_RECORDED",
                  "attempt_id": None, "outcome": UNKNOWN}
        if latest and (latest.get("failure_code") or latest.get("failure_summary")):
            result.update(code=latest.get("failure_code") or UNKNOWN,
                          summary=latest.get("failure_summary") or UNKNOWN,
                          source="ATTEMPT_RECORD", attempt_id=latest["attempt_id"],
                          outcome=latest.get("outcome") or UNKNOWN)
        elif row.get("last_error"):
            result.update(code=row.get("controller_status") or UNKNOWN,
                          summary=row.get("last_error"),
                          source="TASK_ROW_LAST_ERROR",
                          attempt_id=row.get("current_attempt_id"))
        elif row.get("state") in ("SUCCEEDED", "RUNNING", "RECEIVED", "APPROVED"):
            result["source"] = "NOT_APPLICABLE"
        state = row.get("state")
        return _envelope(True, task_id=task_id, open_mode=mode, state=state,
                         history_state="AVAILABLE" if attempts_rows else
                         ("LEGACY_NO_HISTORY" if "attempts" not in _tables(conn)
                          else "NO_ATTEMPT"),
                         failure=result,
                         unknown_fields=[] if result["source"] in
                         ("ATTEMPT_RECORD", "TASK_ROW_LAST_ERROR", "NOT_APPLICABLE")
                         else ["failure_code", "failure_summary"])
    return _read(source, task_id, build)


# ---------------------------------------------------------------------- diff
def diff(source, attempt_a: str, attempt_b: str) -> dict:
    """Field-by-field difference of two attempts of the same task."""
    def build(conn, mode):
        if "attempts" not in _tables(conn):
            return _fail("LEGACY_NO_HISTORY", "该账本尚无历史表")
        rows = {}
        for attempt_id in (attempt_a, attempt_b):
            row = conn.execute("SELECT * FROM attempts WHERE attempt_id = ?",
                               (attempt_id,)).fetchone()
            if row is None:
                return _fail("NOT_FOUND", "没有该执行尝试：%s" % attempt_id)
            rows[attempt_id] = dict(row)
        left, right = rows[attempt_a], rows[attempt_b]
        if left["task_id"] != right["task_id"]:
            return _fail("DIFFERENT_TASK",
                         "两次尝试不属于同一任务：%s / %s" % (left["task_id"],
                                                       right["task_id"]))
        changed, same = [], {}
        for name in DIFF_FIELDS:
            before, after = left.get(name, UNKNOWN), right.get(name, UNKNOWN)
            if before == after:
                same[name] = before
            else:
                changed.append({"field": name, "a": before, "b": after})
        return _envelope(True, open_mode=mode, task_id=left["task_id"],
                         a=attempt_a, b=attempt_b, identical=not changed,
                         changes=changed, same=same,
                         artifact_delta={"a": left.get("artifact_count") or 0,
                                         "b": right.get("artifact_count") or 0})
    try:
        conn, mode = _open(source)
    except HistoryError as exc:
        return _fail(exc.code, exc.message)
    if conn is None:
        return _fail("NO_LEDGER", "账本不存在")
    try:
        return build(conn, mode)
    finally:
        conn.close()


# ------------------------------------------------------- incremental (AE07)
def changes_since(source, *, after_event_id: int = 0, limit: int = 200,
                  task_id: str | None = None) -> dict:
    """Append-only event stream for a polling consumer (AE07 continuous flow).

    The cursor is the highest ``events.event_id`` already seen.  Rows are only
    appended by N02, so ``event_id > cursor`` is a stable, gap-free incremental
    read: re-polling with the returned ``next_cursor`` never duplicates an
    event and never skips one that was committed before the read.
    """
    cursor = max(0, int(after_event_id or 0))
    cap = max(1, min(int(limit or 200), 500))

    def build(conn, mode):
        if "events" not in _tables(conn):
            return _envelope(True, open_mode=mode, events=[], returned=0,
                             next_cursor=cursor, has_more=False,
                             history_state="LEGACY_NO_HISTORY",
                             unknown_fields=["events"] + list(IDENTITY_FIELDS))
        columns = _columns(conn, "events")
        fields = ["event_id", "task_id", "at", "actor", "action", "state", "detail"]
        for name in ("attempt_id", "seq", "lifecycle"):
            if name in columns:
                fields.append(name)
        where = "event_id > ?"
        params = [cursor]
        if task_id:
            where += " AND task_id = ?"
            params.append(task_id)
        rows = [dict(row) for row in conn.execute(
            "SELECT %s FROM events WHERE %s ORDER BY event_id LIMIT ?"
            % (",".join(fields), where), params + [cap + 1])]
        more = len(rows) > cap
        rows = rows[:cap]
        items = []
        for row in rows:
            doc = dict(row)
            doc["detail"] = _loads(doc.get("detail"))
            doc["lifecycle"] = doc.get("lifecycle") or _lifecycle_of(doc.get("action"))
            doc["attempt_id"] = doc.get("attempt_id")
            items.append(doc)
        next_cursor = items[-1]["event_id"] if items else cursor
        return _envelope(True, open_mode=mode, events=items, returned=len(items),
                         next_cursor=next_cursor, has_more=more,
                         history_state="AVAILABLE" if "attempts" in _tables(conn)
                         else "LEGACY_NO_HISTORY",
                         unknown_fields=[] if "attempts" in _tables(conn)
                         else ["attempt_id"] + list(IDENTITY_FIELDS))
    return _read(source, task_id or "", build)


# ------------------------------------------------------------------ composed
def task_history(source, task_id: str, limit: int = 200) -> dict:
    """One call AE03 can render: current state + history + timeline + failure."""
    current = current_state(source, task_id)
    if not current.get("ok"):
        return current
    attempt_list = attempts(source, task_id)
    approval_list = approvals(source, task_id)
    events = timeline(source, task_id, limit=limit)
    fail = failure(source, task_id)
    history_state = attempt_list.get("history_state") or "UNKNOWN"
    attempts_list = attempt_list.get("attempts") or []
    failure_history = [
        {"attempt_id": item.get("attempt_id"), "ordinal": item.get("ordinal"),
         "outcome": item.get("outcome"), "failure_code": item.get("failure_code"),
         "failure_summary": item.get("failure_summary"),
         "stop_reason": item.get("stop_reason"), "started_at": item.get("started_at"),
         "ended_at": item.get("ended_at")}
        for item in attempts_list
        if item.get("outcome") in ("FAILED", "STOPPED", "UNCERTAIN")
    ]
    return _envelope(
        True,
        task_id=task_id,
        history_state=history_state,
        current=current.get("current"),
        current_identity_source=current.get("current_identity_source"),
        attempts=attempts_list,
        approvals=approval_list.get("approvals") or [],
        events=events.get("events") or [],
        failure=fail.get("failure"),
        failure_history=failure_history,
        counts={"attempts": len(attempt_list.get("attempts") or []),
                "approvals": len(approval_list.get("approvals") or []),
                "events": len(events.get("events") or [])},
        unknown_fields=sorted(set(attempt_list.get("unknown_fields") or [])
                              | set(fail.get("unknown_fields") or [])),
        open_mode=current.get("open_mode"),
    )
