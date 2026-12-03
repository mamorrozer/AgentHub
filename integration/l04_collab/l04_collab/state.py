# -*- coding: utf-8 -*-
"""Small durable-state helpers shared by the vendored collaboration pieces.

The L04 layer does not own a second task state.  ``read_state`` always reads
``personal/core``'s ``state.json``; the L04 scratch directory only holds
ledger, plan snapshot, routing decisions and review evidence that are not part
of the task DAG truth.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

L04_DIR_NAME = "l04"


class LockTimeout(RuntimeError):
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
    """Exclusive cross-process advisory lock with a bounded wait."""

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
                    raise LockTimeout("could not lock %s within %.1fs"
                                      % (self.path, self.timeout))
                time.sleep(delay)
                delay = min(0.25, delay * 2)

    def __exit__(self, exc_type, exc, tb):
        if self._fd is not None:
            _unlock_fd(self._fd)
            os.close(self._fd)
            self._fd = None
        return False


def state_lock(project, timeout=30.0):
    """Serialise read-modify-write of ``state.json`` across threads/processes.

    ``state.json`` stays the single task truth source; this lock only prevents
    a concurrent Controller (or a concurrent DAG step in the same Controller)
    from overwriting another step's booking with a stale snapshot.  It is
    re-entrant per thread, because a finish path nests budget settle inside the
    step's own state transaction.
    """
    return _ReentrantLock(Path(project).resolve() / ".agenthub_personal" / "l04"
                          / "state.lock", timeout=timeout)


_LOCAL = threading.local()


class _ReentrantLock:
    def __init__(self, path, timeout=30.0):
        self.key = str(Path(path).resolve())
        self.lock = FileLock(path, timeout=timeout)

    def __enter__(self):
        held = getattr(_LOCAL, "held", None)
        if held is None:
            held = _LOCAL.held = {}
        depth = held.get(self.key, 0)
        if depth == 0:
            self.lock.__enter__()
        held[self.key] = depth + 1
        return self

    def __exit__(self, exc_type, exc, tb):
        held = getattr(_LOCAL, "held", {})
        depth = held.get(self.key, 1) - 1
        if depth <= 0:
            held.pop(self.key, None)
            return self.lock.__exit__(exc_type, exc, tb)
        held[self.key] = depth
        return False


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_json(path, default=None):
    try:
        with Path(path).open("r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (OSError, ValueError, UnicodeDecodeError):
        return {} if default is None else default


def write_json_atomic(path, payload) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".tmp-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        # Windows refuses to replace a file another process (or a scanner) has
        # open.  Retry generously; if the handle never releases, fall back to an
        # in-place write.  Callers hold the state lock, so no concurrent L04
        # writer can interleave, and readers retry on a partial document.
        delay = 0.005
        replaced = False
        for attempt in range(120):
            try:
                os.replace(temp, str(target))
                replaced = True
                break
            except PermissionError:
                time.sleep(delay)
                delay = min(0.08, delay * 1.4)
        if not replaced:
            with target.open("w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
    finally:
        if os.path.exists(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass


def l04_dir(project) -> Path:
    return Path(project).resolve() / ".agenthub_personal" / L04_DIR_NAME


# The vendored modules still call this name; it is the same directory.
k08_dir = l04_dir


def read_state(project) -> dict:
    """Read the single task truth, tolerating a writer mid-replace.

    ``personal/core`` historically rewrote ``state.json`` in place; a concurrent
    reader could see a half-written file or a transient open failure.  L04 hardens
    the writer (see :func:`harden_core_writes`) and retries here, so a live lock
    can never be reported as a missing step or a missing project.
    """
    state_path = Path(project).resolve() / ".agenthub_personal" / "state.json"
    if not state_path.is_file():
        return {}
    delay = 0.005
    for attempt in range(80):
        try:
            with state_path.open("r", encoding="utf-8-sig") as handle:
                doc = json.load(handle)
            if isinstance(doc, dict) and doc.get("steps"):
                return doc
        except (OSError, ValueError, UnicodeDecodeError):
            pass
        time.sleep(delay)
        delay = min(0.05, delay * 1.3)
    return {}


def write_state(project, state) -> None:
    from personal import core  # noqa: WPS433
    core.save_state(Path(project), state)


def save_state(project, state) -> None:
    write_state(project, state)


def harden_core_writes() -> bool:
    """Route ``core.save_state`` through an atomic replace (same payload).

    This changes no state semantics: the same document is written, only the
    last step (``os.replace``) is atomic, so no reader can observe a truncated
    JSON while a DAG step finishes.
    """
    from personal import core  # noqa: WPS433
    if getattr(core, "_l04_atomic_state_writes", False):
        return False

    def _write_json_atomic(path, payload):
        write_json_atomic(path, payload)
        return path

    core.write_json = _write_json_atomic
    core._l04_atomic_state_writes = True
    return True


def append_event(project, event) -> None:
    from personal import core  # noqa: WPS433
    core.append_event(Path(project), event)


def find_step(state, step_id):
    for step in state.get("steps") or []:
        if step.get("step_id") == step_id:
            return step
    return None


def mutate_state(project, mutate):
    """Locked read-modify-write: ``mutate(doc)`` edits the doc in place."""
    with state_lock(project):
        doc = read_state(project)
        outcome = mutate(doc)
        save_state(project, doc)
        return outcome


def ensure_l04_dir(project) -> Path:
    path = l04_dir(project)
    for sub in ("plans", "routing", "reviews", "dispatch", "context", "runs"):
        (path / sub).mkdir(parents=True, exist_ok=True)
    return path
