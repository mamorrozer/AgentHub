"""Shared cross-process project state lock and atomic JSON write.

This file is the mainline home of the lock N04.1 installed as a runtime patch.
It intentionally uses the same lock path as the existing L04 state lock
(``<project>/.agenthub_personal/l04/state.lock``), so older callers and the new
personal.core callers serialize on one object rather than two lookalike locks.

No new scheduler, queue or ledger: this is only a reentrant file lock plus an
atomic replace helper.  On Windows it uses ``msvcrt.locking`` on one byte; on
POSIX it uses ``fcntl.flock``.  The lock is reentrant per thread.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

try:  # Windows
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None

try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

STATE_NAME = ".agenthub_personal"


class ProjectLock:
    def __init__(self):
        self._local = threading.local()
        self._mutex = threading.Lock()

    @staticmethod
    def lock_path(project: Path) -> Path:
        return Path(project).resolve() / STATE_NAME / "l04" / "state.lock"

    def _held(self, path: Path) -> bool:
        return getattr(self._local, "path", None) == str(path) and \
            getattr(self._local, "depth", 0) > 0

    def __enter__(self):
        raise RuntimeError("ProjectLock must be used via state_lock()")

    def __exit__(self, exc_type, exc, tb):
        return False

    def acquire(self, project: Path):
        path = self.lock_path(project)
        path.parent.mkdir(parents=True, exist_ok=True)
        if self._held(path):
            self._local.depth += 1
            return self
        handle = open(path, "a+b")
        last = None
        deadline = time.time() + 30.0
        while time.time() < deadline:
            try:
                handle.seek(0)
                if msvcrt is not None:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                elif fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    raise RuntimeError("no file-locking primitive available")
                self._local.handle = handle
                self._local.path = str(path)
                self._local.depth = 1
                return self
            except OSError as exc:
                last = exc
                try:
                    handle.seek(0)
                    if msvcrt is not None:
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    elif fcntl is not None:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                time.sleep(0.012)
        handle.close()
        raise RuntimeError("project state lock busy: %s (%s)" % (path, last))

    def release(self):
        if getattr(self._local, "depth", 0) <= 0:
            return
        self._local.depth -= 1
        if self._local.depth:
            return
        handle = getattr(self._local, "handle", None)
        if handle is None:
            return
        try:
            handle.seek(0)
            if msvcrt is not None:
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            elif fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
            self._local.handle = None
            self._local.path = None


_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


def state_lock(project: Path):
    text = str(Path(project).resolve())
    with _LOCKS_GUARD:
        lock = _LOCKS.get(text)
        if lock is None:
            lock = _LOCKS[text] = ProjectLock()
    return _LockContext(lock, project)


class _LockContext:
    def __init__(self, lock: ProjectLock, project: Path):
        self.lock = lock
        self.project = project

    def __enter__(self):
        self.lock.acquire(self.project)
        return self

    def __exit__(self, exc_type, exc, tb):
        self.lock.release()
        return False


def atomic_write_json(path: Path, payload) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    with open(temp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)
    return path
