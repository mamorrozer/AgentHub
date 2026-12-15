# -*- coding: utf-8 -*-
"""Cross-process idempotent dispatch ledger.

Why this exists
---------------
K08's ledger serialised a JSON file with a ``threading.RLock``.  That is
correct inside one process and wrong the moment two Controller processes work
on the same project: both can read the same snapshot and both launch.  L04
needs the duplicate-launch guarantee to hold **across processes**, so the
read-modify-write is wrapped in an OS-level advisory file lock and the JSON
document is replaced atomically.

What this ledger is not
-----------------------
It is **not** a budget or quota store.  It records "this dispatch key already
has a launch attempt" and nothing else.  It never reserves, commits, releases
or refunds quota; the SQLite quota engine remains the only fact source for
online allowance and ``ControllerBudget`` remains the only fact source for
orchestration launches.

Semantics
---------
``begin`` returns exactly one of:

* ``START``          -- caller owns the launch and must call ``finish``;
* ``IN_FLIGHT``      -- an identical launch is already running, do not send;
* ``REPLAY_RESULT``  -- a terminal record exists, return the recorded result;
* ``NO_AUTO_REPLAY`` -- an ``UNCERTAIN`` record exists, a human must reconcile.

A record that is ``IN_FLIGHT`` whose owner process died is moved to
``UNCERTAIN`` by :func:`recover_orphans`; it is never replayed automatically.
"""
from __future__ import annotations

import ctypes
import json
import os
import socket
import sys
import time
import uuid
from pathlib import Path

from l04_collab import state

SCHEMA = "l04.dispatch.ledger/1"
TERMINAL = ("RESULT_READY", "FAILED", "BLOCKED", "CANCELLED", "REJECTED")
ACTIVE = ("IN_FLIGHT",)
UNPLAYABLE = ("UNCERTAIN",)
MAX_RECORDS = 4000
LOCK_NAME = "dispatch.lock"
LEDGER_NAME = "dispatch_ledger.json"

PROCESS_TOKEN = "%s:%s" % (os.getpid(), uuid.uuid4().hex[:12])


# ---------------------------------------------------------------------------
# OS-level advisory lock (works without any third-party package)
# ---------------------------------------------------------------------------
class LedgerLockTimeout(RuntimeError):
    pass


def _lock_fd(fd: int) -> None:
    if os.name == "nt":
        import msvcrt  # noqa: WPS433
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl  # noqa: WPS433
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_fd(fd: int) -> None:
    if os.name == "nt":
        import msvcrt  # noqa: WPS433
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    else:
        import fcntl  # noqa: WPS433
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


class FileLock:
    """Exclusive cross-process lock with a bounded wait."""

    def __init__(self, path, timeout=30.0):
        self.path = Path(path)
        self.timeout = float(timeout)
        self._fd = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
        if os.fstat(self._fd).st_size == 0:
            os.write(self._fd, b"0")
        deadline = time.monotonic() + self.timeout
        delay = 0.01
        while True:
            try:
                _lock_fd(self._fd)
                return self
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(self._fd)
                    self._fd = None
                    raise LedgerLockTimeout(
                        "could not lock %s within %.1fs" % (self.path, self.timeout))
                time.sleep(delay)
                delay = min(0.25, delay * 2)

    def __exit__(self, exc_type, exc, tb):
        if self._fd is not None:
            _unlock_fd(self._fd)
            os.close(self._fd)
            self._fd = None
        return False


# ---------------------------------------------------------------------------
# PID liveness without sending a signal
# ---------------------------------------------------------------------------
def pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        kernel32 = ctypes.windll.kernel32  # noqa: WPS433
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) == 0:
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# ledger
# ---------------------------------------------------------------------------
def ledger_path(project) -> Path:
    return state.l04_dir(project) / "dispatch" / LEDGER_NAME


def _load(path: Path) -> dict:
    """Load the ledger; never turn a transient read failure into an empty book."""
    if not path.is_file():
        return {"schema": SCHEMA, "updated_at": state.now(),
                "process": PROCESS_TOKEN, "records": {}}
    delay = 0.005
    for _ in range(60):
        try:
            with path.open("r", encoding="utf-8-sig") as handle:
                doc = json.load(handle)
            if isinstance(doc, dict) and isinstance(doc.get("records"), dict):
                doc.setdefault("schema", SCHEMA)
                return doc
        except (OSError, ValueError, UnicodeDecodeError):
            pass
        time.sleep(delay)
        delay = min(0.05, delay * 1.3)
    raise LedgerLockTimeout("dispatch ledger unreadable: %s" % path)


def _save(path: Path, doc: dict) -> None:
    records = doc.get("records") or {}
    if len(records) > MAX_RECORDS:
        keep = [k for k, v in records.items()
                if v.get("status") in ACTIVE + UNPLAYABLE]
        others = sorted((k for k in records if k not in keep),
                        key=lambda k: records[k].get("updated_at") or "")
        for key in others[:max(0, len(records) - MAX_RECORDS)]:
            records.pop(key, None)
    doc["schema"] = SCHEMA
    doc["updated_at"] = state.now()
    doc["process"] = PROCESS_TOKEN
    state.write_json_atomic(path, doc)


def dispatch_key(step_id, attempt) -> str:
    return "%s#attempt-%s" % (step_id, attempt)


def owner_state(project, key) -> str:
    """``ALIVE`` / ``DEAD`` / ``UNKNOWN`` for the process that claimed a key.

    Used before a second Controller may touch a step: a live owner means the
    launch is still in flight (never steal it); a dead owner means the launch is
    UNCERTAIN (never replay it).
    """
    path = ledger_path(project)
    record = (state.read_json(path, {}).get("records") or {}).get(key) or {}
    if str(record.get("status") or "") not in ACTIVE:
        return "UNKNOWN"
    if str(record.get("owner_host") or "") != socket.gethostname():
        return "UNKNOWN"
    return "ALIVE" if pid_alive(record.get("owner_pid")) else "DEAD"


def begin(project, key, *, step_id="", attempt=1, client="", run_id="",
          timeout=30.0) -> dict:
    """Atomically claim one dispatch key.  Never touches quota."""
    path = ledger_path(project)
    with FileLock(path.parent / LOCK_NAME, timeout=timeout):
        doc = _load(path)
        records = doc["records"]
        record = records.get(key)
        if record:
            status = str(record.get("status") or "")
            if status in ACTIVE:
                record["duplicate_attempts"] = int(record.get("duplicate_attempts", 0)) + 1
                record["updated_at"] = state.now()
                _save(path, doc)
                return {"schema": SCHEMA + ".begin", "action": "IN_FLIGHT",
                        "code": "DISPATCH_IN_FLIGHT", "key": key, "record": record}
            if status in UNPLAYABLE:
                record["duplicate_attempts"] = int(record.get("duplicate_attempts", 0)) + 1
                record["updated_at"] = state.now()
                _save(path, doc)
                return {"schema": SCHEMA + ".begin", "action": "NO_AUTO_REPLAY",
                        "code": "DISPATCH_UNCERTAIN_NO_REPLAY", "key": key,
                        "record": record}
            if status in TERMINAL:
                return {"schema": SCHEMA + ".begin", "action": "REPLAY_RESULT",
                        "code": "DISPATCH_REPLAY_RESULT", "key": key, "record": record}
        record = {
            "key": key,
            "step_id": str(step_id),
            "attempt": int(attempt),
            "client": str(client),
            "run_id": str(run_id),
            "status": "IN_FLIGHT",
            "reason_code": "",
            "result_status": "",
            "owner_pid": os.getpid(),
            "owner_host": socket.gethostname(),
            "owner_token": PROCESS_TOKEN,
            "created_at": state.now(),
            "updated_at": state.now(),
            "heartbeat_at": state.now(),
            "artifact_paths": [],
        }
        records[key] = record
        _save(path, doc)
        return {"schema": SCHEMA + ".begin", "action": "START",
                "code": "", "key": key, "record": record}


def heartbeat(project, key) -> dict:
    path = ledger_path(project)
    with FileLock(path.parent / LOCK_NAME):
        doc = _load(path)
        record = (doc.get("records") or {}).get(key)
        if not record or record.get("status") not in ACTIVE:
            return {"ok": False, "code": "NOT_IN_FLIGHT", "key": key}
        record["heartbeat_at"] = state.now()
        record["updated_at"] = record["heartbeat_at"]
        _save(path, doc)
        return {"ok": True, "key": key, "heartbeat_at": record["heartbeat_at"]}


def finish(project, key, status, *, reason_code="", result_status="",
           artifact_paths=None, run_id="") -> dict:
    """Record a terminal outcome.  Idempotent for an identical terminal status."""
    if status not in TERMINAL + UNPLAYABLE:
        raise ValueError("illegal ledger status %r" % status)
    path = ledger_path(project)
    with FileLock(path.parent / LOCK_NAME):
        doc = _load(path)
        record = (doc.get("records") or {}).get(key)
        if not record:
            return {"ok": False, "code": "UNKNOWN_KEY", "key": key}
        if record.get("status") == status:
            return {"ok": True, "code": "IDEMPOTENT_TERMINAL", "key": key,
                    "record": record}
        if record.get("status") not in ACTIVE:
            return {"ok": False, "code": "ALREADY_TERMINAL", "key": key,
                    "record": record}
        record.update({
            "status": status,
            "reason_code": str(reason_code or ""),
            "result_status": str(result_status or ""),
            "artifact_paths": list(artifact_paths or []),
            "updated_at": state.now(),
            "finished_at": state.now(),
        })
        if run_id:
            record["run_id"] = str(run_id)
        _save(path, doc)
        return {"ok": True, "code": "FINISHED", "key": key, "record": record}


def recover_orphans(project, *, stale_seconds=900, now=None) -> dict:
    """Move dead-owner IN_FLIGHT records to UNCERTAIN; never replay them."""
    path = ledger_path(project)
    recovered = []
    with FileLock(path.parent / LOCK_NAME):
        doc = _load(path)
        stamp = float(now if now is not None else time.time())
        for key, record in (doc.get("records") or {}).items():
            if record.get("status") not in ACTIVE:
                continue
            if record.get("owner_pid") == os.getpid():
                continue
            age = _age_seconds(record.get("heartbeat_at"))
            owner_alive = pid_alive(record.get("owner_pid"))
            if owner_alive and (age is None or age < stale_seconds):
                continue
            record["status"] = "UNCERTAIN"
            record["reason_code"] = "PROCESS_DIED_IN_FLIGHT"
            record["result_status"] = "UNCERTAIN"
            record["updated_at"] = state.now()
            record["finished_at"] = state.now()
            record["recovered_from_pid"] = record.get("owner_pid")
            record["recovered_at"] = state.now()
            recovered.append(key)
        if recovered:
            _save(path, doc)
    return {"schema": SCHEMA + ".recovery", "recovered": recovered,
            "count": len(recovered), "policy": "UNCERTAIN_NO_AUTO_REPLAY"}


def _age_seconds(stamp):
    if not stamp:
        return None
    try:
        from datetime import datetime, timezone
        parsed = datetime.fromisoformat(str(stamp))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - parsed).total_seconds())
    except (ValueError, TypeError):
        return None


def snapshot(project) -> dict:
    return _load(ledger_path(project))


def record_for(project, key) -> dict:
    return (snapshot(project).get("records") or {}).get(key) or {}
