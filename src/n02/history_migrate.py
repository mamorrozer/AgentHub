# -*- coding: utf-8 -*-
"""Safe, reversible migration of the existing N02 ledger to schema v2 (AE04).

Rules encoded here, not left to the operator:

* **Nothing runs implicitly.**  Opening the ledger for normal work never
  migrates it.  A legacy file stays a legacy file until an explicit
  ``task-ledger-migrate --apply`` is run, so production data is never rewritten
  as a side effect of an ordinary read or an ordinary task run.
* **Backup before any change**, taken with ``VACUUM INTO`` (a consistent,
  transaction-independent copy) and verified by SHA-256 and
  ``PRAGMA integrity_check`` before the migration is allowed to start.
* **All-or-nothing.**  DDL and the version stamp share one ``BEGIN IMMEDIATE``
  transaction; a crash leaves the original file untouched.
* **Proof of no data loss.**  The task-row digest is computed before and after
  and must be identical; row counts of every pre-existing table must be
  unchanged.
* **Reversible.**  ``rollback`` restores the verified backup, keeps the
  pre-rollback file for audit, removes stale WAL sidecars of the newer state and
  verifies the restored file before reporting success.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from . import history

SCHEMA = "agenthub.n02.ledger-migration/1"
MAX_ATTEMPTS = 6


class MigrationError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _connect(path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    if read_only:
        uri = "file:%s?mode=ro" % Path(path).as_posix()
        conn = sqlite3.connect(uri, uri=True, timeout=5.0, isolation_level=None)
    else:
        conn = sqlite3.connect(str(path), timeout=15.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def _tables(conn) -> list:
    return [str(row[0]) for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]


def _counts(conn, tables) -> dict:
    out = {}
    for name in tables:
        if not name.replace("_", "").isalnum():
            continue
        try:
            out[name] = int(conn.execute(
                "SELECT COUNT(*) FROM \"%s\"" % name).fetchone()[0])
        except sqlite3.Error:
            out[name] = -1
    return out


def _task_digest(conn) -> str:
    """Stable digest of the current-state rows: proves the data is untouched."""
    columns = history.columns_of(conn, "tasks")
    if not columns:
        return history.UNKNOWN
    order = "task_id" if "task_id" in columns else columns[0]
    picked = [name for name in ("task_id", "state", "updated_at", "content_sha256",
                                "approval_digest") if name in columns] or columns
    digest = hashlib.sha256()
    for row in conn.execute(
            "SELECT %s FROM tasks ORDER BY %s" % (",".join(picked), order)):
        digest.update("|".join("" if value is None else str(value) for value in row)
                      .encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _integrity(conn) -> str:
    try:
        return str(conn.execute("PRAGMA integrity_check").fetchone()[0])
    except sqlite3.Error as exc:
        return "ERROR: %s" % exc


def inspect(db_path) -> dict:
    """Read-only description of one ledger file and what a migration would do."""
    path = Path(db_path)
    if not path.is_file():
        raise MigrationError("LEDGER_MISSING", "账本文件不存在：%s" % path)
    conn = _connect(path, read_only=True)
    try:
        tables = _tables(conn)
        version = history.schema_version(conn)
        has_tasks = "tasks" in tables
        has_history = "attempts" in tables
        pending_columns = []
        if has_tasks:
            present = set(history.columns_of(conn, "tasks"))
            pending_columns = [name for name in history.TASK_COLUMNS
                               if name not in present]
        event_columns = []
        if "events" in tables:
            present = set(history.columns_of(conn, "events"))
            event_columns = [name for name in history.EVENT_COLUMNS
                             if name not in present]
        state = "CURRENT"
        if not has_tasks:
            state = "NOT_N02_LEDGER"
        elif not has_history:
            state = "LEGACY_V1"
        elif version < history.LEDGER_SCHEMA_VERSION:
            state = "HISTORY_UNVERSIONED"
        return {
            "schema": SCHEMA,
            "path": str(path),
            "bytes": path.stat().st_size,
            "sha256": _sha256_file(path),
            "sqlite_user_version": version,
            "target_version": history.LEDGER_SCHEMA_VERSION,
            "state": state,
            "tables": tables,
            "task_row_digest": _task_digest(conn) if has_tasks else history.UNKNOWN,
            "row_counts": _counts(conn, tables),
            "pending_task_columns": pending_columns,
            "pending_event_columns": event_columns,
            "history_tables_present": has_history,
            "wal_present": Path(str(path) + "-wal").exists(),
            "migration_required": state in ("LEGACY_V1", "HISTORY_UNVERSIONED"),
        }
    except sqlite3.Error as exc:
        raise MigrationError("NOT_SQLITE", "无法作为 SQLite 账本读取：%s (%s)"
                             % (path, exc))
    finally:
        conn.close()


def plan(db_path) -> dict:
    """Dry run: exactly what ``apply`` would change, and nothing else."""
    report = inspect(db_path)
    report["dry_run"] = True
    report["actions"] = []
    if report["state"] == "NOT_N02_LEDGER":
        report["actions"] = [{"action": "REFUSE", "why": "缺少 tasks 表，不是 N02 账本"}]
        report["ok"] = False
        return report
    if not report["migration_required"]:
        report["actions"] = [{"action": "NONE", "why": "已是 v%d，无需迁移"
                              % history.LEDGER_SCHEMA_VERSION}]
        report["ok"] = True
        return report
    report["actions"] = [
        {"action": "BACKUP", "how": "VACUUM INTO", "verify": "sha256 + integrity_check"},
        {"action": "CREATE_TABLE", "names": list(history.REQUIRED_HISTORY_TABLES)},
        {"action": "ADD_COLUMN", "names": report["pending_task_columns"]},
        {"action": "ADD_COLUMN", "names": report["pending_event_columns"]},
        {"action": "STAMP_VERSION", "to": history.LEDGER_SCHEMA_VERSION},
        {"action": "VERIFY", "checks": ["integrity_check", "task_row_digest",
                                        "row_counts", "tables_present"]},
    ]
    report["ok"] = True
    return report


def _backup(db_path: Path, backup_dir: Path) -> dict:
    backup_dir.mkdir(parents=True, exist_ok=True)
    source = inspect(db_path)
    target = Path(backup_dir) / ("ledger-%s-v%d-to-v%d-%s.db" % (
        db_path.stem, max(0, source["sqlite_user_version"]),
        history.LEDGER_SCHEMA_VERSION, _stamp()))
    if target.exists():
        raise MigrationError("BACKUP_EXISTS", "备份已存在：%s" % target)
    conn = _connect(db_path)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        pass
    try:
        conn.execute("VACUUM INTO ?", (str(target),))
    except sqlite3.Error as exc:
        conn.close()
        # Fallback: a closed, checkpointed file is a consistent copy.
        try:
            shutil.copyfile(str(db_path), str(target))
        except OSError:
            raise MigrationError("BACKUP_FAILED", "备份失败：%s (%s)" % (exc, target))
    else:
        conn.close()
    if not target.is_file() or target.stat().st_size == 0:
        raise MigrationError("BACKUP_EMPTY", "备份文件为空：%s" % target)
    digest = _sha256_file(target)
    check = _connect(target, read_only=True)
    try:
        integrity = _integrity(check)
        tables = _tables(check)
    finally:
        check.close()
    if integrity != "ok":
        raise MigrationError("BACKUP_CORRUPT", "备份完整性检查失败：%s" % integrity)
    if "tasks" not in tables:
        raise MigrationError("BACKUP_NOT_LEDGER", "备份缺少 tasks 表：%s" % target)
    return {"path": str(target), "sha256": digest, "bytes": target.stat().st_size,
            "integrity": integrity, "source_sha256": source["sha256"]}


def _apply_schema(conn) -> dict:
    """One transaction: DDL + version stamp.  Bounded retry on lock races."""
    last = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            conn.execute("BEGIN IMMEDIATE")
            added = history.ensure_schema(conn)
            conn.execute(
                "INSERT OR REPLACE INTO ledger_migrations(migration_id, from_version, "
                "to_version, applied_at, backup_path, backup_sha256, tool, note) "
                "VALUES (?,?,?,?,?,?,?,?)",
                ("AE04-v1-to-v2", 1, history.LEDGER_SCHEMA_VERSION, _iso(),
                 None, None, "AE04", "additive history schema"))
            conn.execute("COMMIT")
            return added
        except sqlite3.Error as exc:
            last = exc
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            text = str(exc).lower()
            if "locked" not in text and "readonly" not in text and "busy" not in text:
                raise
            time.sleep(0.05 * attempt)
    raise MigrationError("MIGRATION_LOCKED", "迁移多次重试仍被锁：%s" % last)


def apply(db_path, *, backup_dir, tool: str = "AE04") -> dict:
    """Migrate one ledger copy in place, with backup, verification and receipts."""
    path = Path(db_path)
    before = inspect(path)
    if before["state"] == "NOT_N02_LEDGER":
        raise MigrationError("NOT_N02_LEDGER", "缺少 tasks 表，拒绝迁移：%s" % path)
    if not before["migration_required"]:
        return {"schema": SCHEMA, "ok": True, "result": "ALREADY_CURRENT",
                "before": before, "after": before}
    backup = _backup(path, Path(backup_dir))
    conn = _connect(path)
    try:
        present_tables = _tables(conn)
        before_counts = _counts(conn, present_tables)
        before_digest = _task_digest(conn)
        _apply_schema(conn)
        after_counts = _counts(conn, present_tables)
        after_digest = _task_digest(conn)
        integrity = _integrity(conn)
        tables = _tables(conn)
        missing = [name for name in history.REQUIRED_HISTORY_TABLES if name not in tables]
        columns_ok = all(name in history.columns_of(conn, "tasks")
                         for name in history.TASK_COLUMNS)
        conn.execute(
            "UPDATE ledger_migrations SET backup_path=?, backup_sha256=? "
            "WHERE migration_id='AE04-v1-to-v2'",
            (backup["path"], backup["sha256"]))
    finally:
        conn.close()
    after = inspect(path)
    checks = {
        "integrity_check": integrity == "ok",
        "history_tables_present": not missing,
        "task_columns_present": columns_ok,
        "task_row_digest_unchanged": before_digest == after_digest,
        "row_counts_unchanged": before_counts == after_counts,
        "version_stamped": after["sqlite_user_version"] == history.LEDGER_SCHEMA_VERSION,
    }
    ok = all(checks.values())
    result = {
        "schema": SCHEMA, "ok": ok,
        "result": "MIGRATED" if ok else "MIGRATED_WITH_WARNINGS",
        "tool": tool,
        "backup": backup,
        "before": before,
        "after": after,
        "checks": checks,
        "check_failures": [name for name, value in checks.items() if not value],
        "rollback": {"backup_path": backup["path"], "backup_sha256": backup["sha256"]},
    }
    if not ok:
        result["recommended_action"] = "ROLLBACK"
    return result


def verify_backup(backup_path, *, expected_sha256: str | None = None) -> dict:
    path = Path(backup_path)
    if not path.is_file():
        raise MigrationError("BACKUP_MISSING", "备份不存在：%s" % path)
    digest = _sha256_file(path)
    try:
        conn = _connect(path, read_only=True)
        try:
            integrity = _integrity(conn)
            tables = _tables(conn)
            version = history.schema_version(conn)
            counts = _counts(conn, tables)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise MigrationError("BACKUP_UNUSABLE",
                             "备份无法作为 SQLite 打开：%s (%s)" % (path, exc))
    return {
        "schema": SCHEMA, "path": str(path), "sha256": digest,
        "expected_sha256": expected_sha256,
        "sha256_matches": (expected_sha256 is None or digest == expected_sha256),
        "integrity": integrity, "tables": tables, "sqlite_user_version": version,
        "row_counts": counts, "ok": integrity == "ok" and "tasks" in tables,
    }


def rollback(db_path, backup_path, *, expected_sha256: str | None = None,
             keep_current: bool = True) -> dict:
    """Restore a verified backup over ``db_path``.

    The newer state is copied aside first (``keep_current``), the backup hash and
    integrity are re-checked, stale ``-wal``/``-shm`` sidecars of the newer state
    are removed, and the restored file is verified before success is reported.
    """
    target = Path(db_path)
    backup = Path(backup_path)
    check = verify_backup(backup, expected_sha256=expected_sha256)
    if not check["ok"]:
        raise MigrationError("BACKUP_UNUSABLE", "备份不可用：%s" % check)
    if not check["sha256_matches"]:
        raise MigrationError("BACKUP_HASH_MISMATCH",
                             "备份哈希不匹配：%s != %s" % (check["sha256"],
                                                       expected_sha256))
    keep = None
    if keep_current and target.is_file():
        keep = target.with_name("%s.pre-rollback-%s%s" % (
            target.stem, _stamp(), target.suffix))
        shutil.copyfile(str(target), str(keep))
        if _sha256_file(keep) != _sha256_file(target):
            raise MigrationError("ROLLBACK_COPY_FAILED", "无法保存当前账本副本")
    temp = target.with_name("%s.restore-%s.tmp" % (target.stem, _stamp()))
    shutil.copyfile(str(backup), str(temp))
    if _sha256_file(temp) != check["sha256"]:
        temp.unlink(missing_ok=True)
        raise MigrationError("RESTORE_COPY_MISMATCH", "恢复副本哈希不一致")
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(target) + suffix)
        if sidecar.exists():
            sidecar.unlink()
    os.replace(str(temp), str(target))
    restored = inspect(target)
    restored_conn = _connect(target, read_only=True)
    try:
        integrity = _integrity(restored_conn)
        restored_digest = _task_digest(restored_conn)
    finally:
        restored_conn.close()
    receipt = {
        "schema": SCHEMA, "result": "ROLLED_BACK", "ok": integrity == "ok",
        "target": str(target), "backup": str(backup),
        "backup_sha256": check["sha256"],
        "restored_sha256": _sha256_file(target),
        "restored_task_row_digest": restored_digest,
        "restored_integrity": integrity,
        "pre_rollback_copy": str(keep) if keep else None,
        "restored_state": restored["state"],
        "restored_user_version": restored["sqlite_user_version"],
    }
    return receipt


def write_receipt(receipt_path, payload) -> Path:
    path = Path(receipt_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    import json
    with open(temp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2,
                                sort_keys=True, default=str) + "\n")
    os.replace(str(temp), str(path))
    return path
