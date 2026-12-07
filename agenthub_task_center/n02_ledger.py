# -*- coding: utf-8 -*-
"""Read-only access to an N02 ledger.

Two rules, both enforced here rather than by convention:

1. the database is opened ``mode=ro`` (and ``query_only`` is also set).  No
   helper in this module has an INSERT/UPDATE/DELETE statement;
2. a WAL file that cannot be shared read-only is reported as
   ``wal-unavailable`` instead of being copied, checkpointed or truncated.

The DB is never duplicated: a "copy the ledger somewhere and read the copy"
approach would create a second record of truth, which the S02 brief forbids.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

JSON_COLUMNS = ("constraints", "allowed_files", "expected_artifacts",
                "required_capabilities", "budget", "authorization", "workflow")

STATES = ("RECEIVED", "APPROVED", "RUNNING", "SUCCEEDED", "FAILED",
          "UNCERTAIN", "REJECTED", "INVALIDATED")


class LedgerError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _connect(db_path: Path) -> tuple[sqlite3.Connection, str]:
    """Open the ledger read-only.  Returns (connection, mode-used)."""
    return open_read_only(db_path)


def _corrupt_error(exc) -> bool:
    """True when SQLite says the *file* cannot be parsed (not a lock race).

    ``SQLITE_CORRUPT`` (11) and ``SQLITE_NOTADB`` (26) are the two result codes
    that mean "the bytes are not a usable database".  They must never be
    retried, copied or repaired implicitly; the only recovery is the verified
    backup path (``task-ledger-migrate --rollback``).
    """
    code = getattr(exc, "sqlite_errorcode", None)
    if code in (11, 26):
        return True
    text = str(exc).lower()
    return ("malformed" in text or "not a database" in text
            or "file is encrypted" in text)


def open_read_only(db_path: Path) -> tuple[sqlite3.Connection, str]:
    """Open the ledger read-only.  Returns (connection, mode-used).

    This is the single read-only entry point used by the task centre; AE04's
    history reader reuses it so no second read policy can drift from this one.
    """
    uri = "file:%s?mode=ro" % Path(db_path).as_posix()
    con = None
    try:
        con = sqlite3.connect(uri, uri=True, timeout=2.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA query_only=1")
        con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
        return con, "ro"
    except sqlite3.Error as first:
        # A half-open connection still owns a file handle on Windows; leaving it
        # open would block the verified restore (os.replace) later.
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass
        if _corrupt_error(first):
            raise LedgerError("LEDGER_CORRUPT",
                              "账本文件已损坏，不能作为 SQLite 读取：%s" % first)
        # A live writer can hold the -shm file in a way a read-only handle
        # cannot attach to.  ``immutable=1`` reads the committed image without
        # touching locks; it may miss bytes still sitting in an unmerged WAL,
        # and that fact is surfaced in the answer instead of hidden.
        con = None
        try:
            con = sqlite3.connect("file:%s?immutable=1&mode=ro" % Path(db_path).as_posix(),
                                  uri=True, timeout=2.0)
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA query_only=1")
            con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
            return con, "immutable"
        except sqlite3.Error as second:
            if con is not None:
                try:
                    con.close()
                except sqlite3.Error:
                    pass
            if _corrupt_error(second):
                raise LedgerError("LEDGER_CORRUPT",
                                  "账本文件已损坏，不能作为 SQLite 读取：%s" % second)
            raise LedgerError("LEDGER_UNAVAILABLE", str(first))


def _loads(value, fallback=None):
    if value is None:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


def row_to_dict(row: sqlite3.Row) -> dict:
    item = {key: row[key] for key in row.keys()}
    for column in JSON_COLUMNS:
        if column in item:
            item[column] = _loads(item[column])
    return item


def list_tasks(source, limit: int = 400) -> dict:
    """Every task row of a source, plus per-state counts."""
    if source.ledger is None or not Path(source.ledger).is_file():
        return {"state": "no-ledger", "detail": "账本不存在",
                "tasks": [], "counts": {}, "open_mode": "none"}
    con, mode = _connect(Path(source.ledger))
    try:
        counts = {name: 0 for name in STATES}
        for row in con.execute("SELECT state, COUNT(*) AS n FROM tasks GROUP BY state"):
            counts[str(row["state"])] = int(row["n"])
        rows = [row_to_dict(row) for row in con.execute(
            "SELECT * FROM tasks ORDER BY received_at DESC LIMIT ?", (int(limit),))]
        # The tasks table has no artifact column: registered artifacts live in
        # the ``artifacts`` table.  Attach them per task in one query so list
        # rows can be reported without a second connection per task.
        artifacts = {}
        for row in con.execute("SELECT * FROM artifacts ORDER BY step_id, name"):
            artifacts.setdefault(str(row["task_id"]), []).append({
                "name": row["name"], "step_id": row["step_id"],
                "sha256": row["sha256"], "size": row["size"],
                "rel_path": row["rel_path"], "created_at": row["created_at"]})
        for row in rows:
            row["artifacts"] = artifacts.get(str(row.get("task_id")), [])
        rejected = con.execute("SELECT COUNT(*) FROM rejects").fetchone()[0]
    finally:
        con.close()
    return {"state": "ok", "tasks": rows, "counts": counts,
            "rejected_files": int(rejected), "open_mode": mode,
            "wal_present": Path(str(source.ledger) + "-wal").exists()}


def task_detail(source, task_id: str) -> dict:
    if source.ledger is None or not Path(source.ledger).is_file():
        raise LedgerError("NO_LEDGER", "账本不存在")
    con, mode = _connect(Path(source.ledger))
    try:
        row = con.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            raise LedgerError("NOT_FOUND", "账本中没有该任务：%s" % task_id)
        task = row_to_dict(row)
        task["artifacts"] = [dict(item) for item in con.execute(
            "SELECT name, step_id, sha256, size, rel_path, created_at FROM artifacts "
            "WHERE task_id = ? ORDER BY step_id, name", (task_id,))]
        task["events"] = []
        for event in con.execute("SELECT * FROM events WHERE task_id = ? "
                                 "ORDER BY event_id DESC LIMIT 40", (task_id,)):
            item = dict(event)
            item["detail"] = _loads(item.get("detail"))
            task["events"].append(item)
        reject = con.execute("SELECT * FROM rejects WHERE file_sha256 = ?",
                             (task.get("file_sha256") or "",)).fetchone()
        task["reject"] = dict(reject) if reject else None
    finally:
        con.close()
    task["open_mode"] = mode
    return task


def estimate_running_orphan(task: dict, grace_seconds: int = 60) -> bool:
    """Same heuristic N02 uses: RUNNING outside budget+grace is an orphan."""
    from datetime import datetime, timedelta, timezone
    started = task.get("execution_started_at")
    if not started:
        return True
    try:
        text = str(started).replace("Z", "+00:00")
        moment = datetime.fromisoformat(text)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    budget = task.get("budget") or {}
    window = int(budget.get("max_runtime_seconds") or 0) + int(grace_seconds) + 30
    return datetime.now(timezone.utc) > moment + timedelta(seconds=window)


def lookup(source, *, task_id: str = "", task_key: str = "",
           content: str = "") -> dict | None:
    """Find an existing row by any of the three duplicate gates N02 uses."""
    if source.ledger is None or not Path(source.ledger).is_file():
        return None
    con, _mode = _connect(Path(source.ledger))
    try:
        row = None
        if task_id:
            row = con.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None and task_key:
            row = con.execute("SELECT * FROM tasks WHERE task_key = ? "
                              "ORDER BY received_at LIMIT 1", (task_key,)).fetchone()
        if row is None and content:
            row = con.execute("SELECT * FROM tasks WHERE content_sha256 = ? "
                              "ORDER BY received_at LIMIT 1", (content,)).fetchone()
        return row_to_dict(row) if row is not None else None
    finally:
        con.close()


def inbox_drafts(source) -> list:
    """Draft files waiting in the write-only inbox, with their file hash."""
    root = source.inbox
    if root is None or not Path(root).is_dir():
        return []
    out = []
    for path in sorted(Path(root).glob("*.json")):
        item = {"file": path.name, "path": str(path), "bytes": path.stat().st_size,
                "file_sha256": "", "task_id": path.stem.replace(".task", ""),
                "project_id": "", "template": "", "mode": "L0", "schema": "",
                "valid_shape": False, "detail": ""}
        try:
            item["file_sha256"] = sha256_file(path)
            body = json.loads(path.read_text(encoding="utf-8-sig"))
            item["task_id"] = str(body.get("task_id") or item["task_id"])
            item["project_id"] = str(body.get("project_id") or "")
            item["schema"] = str(body.get("schema") or "")
            workflow = body.get("workflow") if isinstance(body.get("workflow"), dict) else None
            if workflow:
                item["mode"] = "WORKFLOW"
                item["template"] = str(workflow.get("template") or "")
            item["valid_shape"] = bool(body.get("task_id") and body.get("project_id")
                                       and body.get("goal") and body.get("allowed_files"))
            item["goal"] = str(body.get("goal") or "")[:200]
        except (OSError, ValueError) as exc:
            item["detail"] = "draft unreadable: %s" % exc
        out.append(item)
    return out
