"""One cross-platform SQLite schema initializer for every local store.

The historical defect (A4 ``RC-A2-DBINIT-RACE``) was that
``DispatchAuthority.__init__`` and ``plan_store.init_plan_db`` implemented
schema creation differently: one had no busy timeout and no retry, the other
retried on a substring match.  On Windows a concurrent first create surfaces
as ``attempt to write a readonly database`` even though the file and directory
are writable; an unbounded or absent retry turned a transient sharing race into
45 test failures.

This module makes the policy explicit and shared:

* every connection uses a real ``timeout`` and ``PRAGMA busy_timeout``;
* schema DDL runs inside one ``BEGIN IMMEDIATE`` transaction;
* only transient lock/share races are retried, with bounded exponential
  backoff and jitter;
* every attempt records ``sqlite_errorcode`` / ``sqlite_errorname``;
* genuine permission, corruption and not-a-database errors fail immediately;
* repeated initialization is idempotent (``IF NOT EXISTS`` everywhere).

It deliberately does not promise atomicity across two different database
files.  That is impossible with plain SQLite; callers must use outbox/inbox or
explicit reconciliation instead.
"""
from __future__ import annotations

import os
import random
import sqlite3
import stat
import time
from dataclasses import dataclass, field

SQLITE_OK = 0
SQLITE_BUSY = 5
SQLITE_LOCKED = 6
SQLITE_READONLY = 8
SQLITE_IOERR = 10
SQLITE_CORRUPT = 11
SQLITE_CANTOPEN = 14
SQLITE_NOTADB = 26

DEFAULT_TIMEOUT = 30.0
DEFAULT_BUSY_TIMEOUT_MS = 30000
DEFAULT_ATTEMPTS = 12


class SchemaInitError(sqlite3.OperationalError):
    """Schema creation failed after bounded retries or hit a permanent error.

    It subclasses ``sqlite3.OperationalError`` so existing callers that only
    distinguish "database error" keep working, while ``as_dict()`` carries the
    recorded ``sqlite_errorcode`` / ``sqlite_errorname`` and retry history.
    """

    def __init__(self, message, *, path, attempts, errorcode=None, errorname=None,
                 classification="PERMANENT", history=None):
        super().__init__(message)
        self.path = path
        self.attempts = attempts
        self.errorcode = errorcode
        self.errorname = errorname
        self.classification = classification
        self.history = history or []

    def as_dict(self):
        return {
            "error": str(self),
            "path": self.path,
            "attempts": self.attempts,
            "sqlite_errorcode": self.errorcode,
            "sqlite_errorname": self.errorname,
            "classification": self.classification,
            "history": self.history,
        }


@dataclass
class InitReport:
    path: str
    attempts: int = 0
    transient_retries: int = 0
    errorcodes: list = field(default_factory=list)
    errornames: list = field(default_factory=list)
    elapsed_ms: float = 0.0
    journal_mode: str = ""

    def as_dict(self):
        return {
            "path": self.path,
            "attempts": self.attempts,
            "transient_retries": self.transient_retries,
            "sqlite_errorcodes": list(self.errorcodes),
            "sqlite_errornames": list(self.errornames),
            "elapsed_ms": round(self.elapsed_ms, 3),
            "journal_mode": self.journal_mode,
        }


def error_info(exc):
    """Return ``(sqlite_errorcode, sqlite_errorname)`` for any exception."""
    code = getattr(exc, "sqlite_errorcode", None)
    name = getattr(exc, "sqlite_errorname", None)
    if code is None and isinstance(exc, sqlite3.Error):
        # Python 3.10 exposes only the primary result string.  Normalise the
        # common lock/readonly/corrupt messages to the numeric result codes so
        # diagnostics are identical across 3.10/3.12/3.13.
        text = str(exc).lower()
        if "database is locked" in text:
            return SQLITE_BUSY, "SQLITE_BUSY"
        if "database table is locked" in text:
            return SQLITE_LOCKED, "SQLITE_LOCKED"
        if "attempt to write a readonly database" in text:
            return SQLITE_READONLY, "SQLITE_READONLY"
        if "file is not a database" in text:
            return SQLITE_NOTADB, "SQLITE_NOTADB"
        if "database disk image is malformed" in text:
            return SQLITE_CORRUPT, "SQLITE_CORRUPT"
        if "unable to open database file" in text:
            return SQLITE_CANTOPEN, "SQLITE_CANTOPEN"
        for candidate, candidate_name in (
                (SQLITE_BUSY, "SQLITE_BUSY"), (SQLITE_LOCKED, "SQLITE_LOCKED"),
                (SQLITE_READONLY, "SQLITE_READONLY"), (SQLITE_CORRUPT, "SQLITE_CORRUPT"),
                (SQLITE_NOTADB, "SQLITE_NOTADB"), (SQLITE_CANTOPEN, "SQLITE_CANTOPEN")):
            if candidate_name in str(exc).upper():
                return candidate, candidate_name
    return code, name


def _path_is_writable(path):
    """Conservative writability check used only to disambiguate READONLY races.

    A genuine read-only file (permission bits or Windows read-only attribute)
    makes this False, so a real permission error is never retried.
    """
    parent = os.path.dirname(os.path.abspath(path)) or "."
    if not os.path.isdir(parent) or not os.access(parent, os.W_OK | os.X_OK):
        return False
    if not os.path.exists(path):
        return True
    try:
        st = os.stat(path)
    except OSError:
        return False
    if os.name == "nt" and not (st.st_mode & stat.S_IWRITE):
        return False
    return os.access(path, os.W_OK)


def classify_error(exc, path):
    """Classify one initialization error as transient or permanent.

    Returns ``(transient: bool, errorcode, errorname, classification)``.
    The Windows "readonly" message is only transient when the path is in fact
    writable; otherwise it is a genuine permission failure.
    """
    code, name = error_info(exc)
    message = str(exc).lower()
    if code in (SQLITE_BUSY, SQLITE_LOCKED):
        return True, code, name, "TRANSIENT_LOCK"
    if code == SQLITE_READONLY:
        if os.name == "nt" and _path_is_writable(path):
            return True, code, name, "TRANSIENT_WINDOWS_SHARING_RACE"
        return False, code, name, "PERMISSION_DENIED"
    if code == SQLITE_CORRUPT or code == SQLITE_NOTADB:
        return False, code, name, "DATABASE_CORRUPT"
    if code == SQLITE_CANTOPEN:
        return False, code, name, "CANNOT_OPEN"
    if code == SQLITE_IOERR:
        return False, code, name, "IO_ERROR"
    if "database is locked" in message:
        return True, code, name or "SQLITE_LOCKED_MESSAGE", "TRANSIENT_LOCK"
    if "attempt to write a readonly database" in message:
        if os.name == "nt" and _path_is_writable(path):
            return True, code, name or "SQLITE_READONLY_MESSAGE", "TRANSIENT_WINDOWS_SHARING_RACE"
        return False, code, name or "SQLITE_READONLY_MESSAGE", "PERMISSION_DENIED"
    if "file is not a database" in message:
        return False, code, name or "SQLITE_NOTADB", "DATABASE_CORRUPT"
    return False, code, name, "PERMANENT"


def connect(path, *, timeout=DEFAULT_TIMEOUT, busy_timeout_ms=DEFAULT_BUSY_TIMEOUT_MS,
            read_only=False, row_factory=True):
    """Open one connection with the shared timeout and busy-timeout policy."""
    if read_only:
        uri = "file:%s?mode=ro" % _uri_path(path)
        conn = sqlite3.connect(uri, timeout=timeout, isolation_level=None, uri=True)
    else:
        conn = sqlite3.connect(path, timeout=timeout, isolation_level=None)
    if row_factory:
        conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=%d" % int(busy_timeout_ms))
    try:
        conn.execute("PRAGMA foreign_keys=ON")
    except sqlite3.Error:
        pass
    return conn


def _uri_path(path):
    absolute = os.path.abspath(path).replace("\\", "/")
    if absolute.startswith("/"):
        return absolute
    return "/" + absolute


def _run_script(conn, script):
    """Run one explicit transaction that contains BEGIN ... COMMIT."""
    conn.executescript(script)


def initialize_database(path, schema_sql, migrate=None, *,
                        attempts=DEFAULT_ATTEMPTS, timeout=DEFAULT_TIMEOUT,
                        busy_timeout_ms=DEFAULT_BUSY_TIMEOUT_MS,
                        base_delay=0.02, max_delay=0.5,
                        user_version=None, connection_factory=None):
    """Create or upgrade a SQLite store exactly once, safely under contention.

    ``schema_sql`` must only contain idempotent DDL (``IF NOT EXISTS``).  The
    DDL and ``migrate(conn)`` share ONE ``BEGIN IMMEDIATE`` transaction, so a
    crash or a failing migration cannot leave a half-created schema.

    ``connection_factory`` lets a store reuse its own context manager (for
    example ``DispatchAuthority._connect``) while keeping the single retry and
    error-classification policy.
    """
    absolute = os.path.abspath(path)
    parent = os.path.dirname(absolute)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)

    report = InitReport(path=absolute)
    started = time.monotonic()
    history = []
    last_exc = None
    for attempt in range(1, attempts + 1):
        report.attempts = attempt
        conn = None
        cm = None
        try:
            if connection_factory is not None:
                cm = connection_factory()
                conn = cm.__enter__()
            else:
                conn = connect(absolute, timeout=timeout, busy_timeout_ms=busy_timeout_ms)
            # BEGIN is part of the script; executescript() implicitly commits
            # only a *pending* transaction, and we deliberately do not end the
            # transaction here.  Migration runs on the very same transaction.
            conn.executescript("BEGIN IMMEDIATE;\n%s" % schema_sql.strip())
            if migrate is not None:
                migrate(conn)
            if user_version is not None:
                conn.execute("PRAGMA user_version=%d" % int(user_version))
            conn.commit()
            report.journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            report.elapsed_ms = (time.monotonic() - started) * 1000
            return report
        except (sqlite3.Error, OSError) as exc:
            last_exc = exc
            if conn is not None:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
            transient, code, name, classification = classify_error(exc, absolute)
            history.append({"attempt": attempt, "error": "%s: %s" % (type(exc).__name__, exc),
                            "sqlite_errorcode": code, "sqlite_errorname": name,
                            "classification": classification,
                            "transient": transient})
            report.errorcodes.append(code)
            report.errornames.append(name)
            if not transient:
                raise SchemaInitError(
                    "database initialization failed permanently: %s" % exc,
                    path=absolute, attempts=attempt, errorcode=code, errorname=name,
                    classification=classification, history=history) from exc
            if attempt >= attempts:
                break
            report.transient_retries += 1
            delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
            time.sleep(delay + random.uniform(0, delay * 0.25))
        finally:
            if cm is not None:
                try:
                    cm.__exit__(None, None, None)
                except Exception:
                    pass
            elif conn is not None:
                conn.close()
    code, name = error_info(last_exc)
    raise SchemaInitError(
        "database initialization exhausted %d bounded attempts: %s" % (attempts, last_exc),
        path=absolute, attempts=attempts, errorcode=code, errorname=name,
        classification="RETRY_EXHAUSTED", history=history) from last_exc


def quote_identifier(name):
    """Quote a trusted internal identifier for migration DDL only."""
    if not isinstance(name, str) or not name.replace("_", "").isalnum():
        raise ValueError("unsafe SQL identifier")
    return "'%s'" % name
