"""Small durable JSON/JSONL storage helpers (standard library only)."""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

_LOCKS = {}
_LOCKS_GUARD = threading.Lock()
_OS_LOCKS = {}


def _lock_handle(handle, *, blocking=True) -> None:
    """Cross-process exclusive lock, optionally try just once."""
    deadline = time.monotonic() + (20 if blocking else 0)
    if os.name == "nt":
        import msvcrt
        while True:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("timed out waiting for a file lock")
                time.sleep(0.02)
    import fcntl
    while True:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise TimeoutError("timed out waiting for a file lock")
            time.sleep(0.02)


def _unlock_handle(handle) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def lock_for(path):
    key = os.path.normcase(str(Path(path).resolve()))
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[key] = lock
    return lock


def read_json(path, default=None):
    path = Path(path)
    if not path.is_file():
        return default
    with path.open("r", encoding="utf-8") as stream:
        return json.load(stream)


def atomic_write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp.%d.%d" % (os.getpid(), threading.get_ident()))
    with temp.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True)
        stream.write("\n")
    for attempt in range(6):
        try:
            os.replace(temp, path)
            return path
        except PermissionError:
            if attempt == 5:
                try:
                    temp.unlink()
                except OSError:
                    pass
                raise
            time.sleep(0.05)
    return path


def append_jsonl(path, value, *, exclusive=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "x" if exclusive and path.suffix != ".jsonl" else "a"
    with path.open(mode, encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, sort_keys=True)
        stream.write("\n")
    return path


def write_json_exclusive(path, value):
    """Create one immutable evidence file; duplicate creation is a hard error."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True)
        stream.write("\n")
    return path


def sha256_file(path):
    import hashlib
    path = Path(path)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


@contextlib.contextmanager
def path_lock(path, *, blocking=True):
    """Thread + process lock for one durable JSON path.

    The thread RLock alone never protected two Worker/Panel processes; the
    OS file lock (<path>.lock) is what makes reserve/consume atomic.
    """
    key = os.path.normcase(str(Path(path).resolve()))
    with _LOCKS_GUARD:
        state = _OS_LOCKS.get(key)
        if state is None:
            state = {"entry": threading.RLock(), "depth": 0, "handle": None}
            _OS_LOCKS[key] = state
    if not state["entry"].acquire(blocking=blocking):
        raise TimeoutError("timed out waiting for a file lock")
    try:
        if state["depth"] == 0:
            lock_path = Path(str(path) + ".lock")
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            handle = lock_path.open("a+b")
            try:
                if handle.tell() == 0:
                    handle.write(b"L")
                    handle.flush()
                    os.fsync(handle.fileno())
                _lock_handle(handle, blocking=blocking)
            except BaseException:
                handle.close()
                raise
            state["handle"] = handle
        state["depth"] += 1
        try:
            yield
        finally:
            state["depth"] -= 1
            if state["depth"] == 0:
                handle, state["handle"] = state["handle"], None
                _unlock_handle(handle)
                handle.close()
    finally:
        state["entry"].release()
