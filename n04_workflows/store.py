# -*- coding: utf-8 -*-
"""Assignment ledger: one task key is assigned to exactly one workspace.

The ledger is a small JSON document guarded by an OS file lock and written with
atomic replace, so two batch runners cannot both claim the same task.  A
completed task is *reused* (zero new launches) instead of being assigned again.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from pathlib import Path

from n04_workflows import hashing

SCHEMA = "n04.assignments/1"


class AssignmentConflict(RuntimeError):
    pass


class FileLock:
    def __init__(self, path, timeout=15.0):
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
                if os.name == "nt":
                    import msvcrt  # noqa: WPS433
                    os.lseek(self._fd, 0, os.SEEK_SET)
                    msvcrt.locking(self._fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl  # noqa: WPS433
                    fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(self._fd)
                    self._fd = None
                    raise AssignmentConflict("assignment ledger is busy")
                time.sleep(delay)
                delay = min(0.25, delay * 2)

    def __exit__(self, exc_type, exc, tb):
        if self._fd is None:
            return False
        try:
            if os.name == "nt":
                import msvcrt  # noqa: WPS433
                os.lseek(self._fd, 0, os.SEEK_SET)
                msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl  # noqa: WPS433
                fcntl.flock(self._fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(self._fd)
        self._fd = None
        return False


def task_key(source_digest: str, template: str, goal: str,
             owned_files: list, policy: str | None = None) -> str:
    """Stable assignment key.

    ``policy`` is the bridge's template-policy digest.  It is optional so old
    lab ledgers that predate N04.1 keep their original key formula; new tasks
    always pass it.  The key is the only cross-entry idempotency handle: N02
    and N04 compute it from the same canonical tuple.
    """
    payload = {"source": source_digest, "template": template,
               "goal": goal, "owned": sorted(str(p) for p in owned_files)}
    if policy:
        payload["policy"] = str(policy)
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return "tk-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def path(root) -> Path:
    return Path(root) / "state" / "assignments.json"


def load(root) -> dict:
    return hashing.read_json(path(root), {"schema": SCHEMA, "tasks": {}})


def save(root, doc: dict) -> None:
    hashing.write_json(path(root), doc)


def get(root, key: str) -> dict:
    return (load(root).get("tasks") or {}).get(key) or {}


def claim(root, key: str, *, task_id: str, batch_id: str,
          workspace: str) -> dict:
    """Claim a task key or report why it must not be assigned again."""
    lock_path = Path(root) / "state" / "assignments.lock"
    with FileLock(lock_path):
        doc = load(root)
        tasks = doc.setdefault("tasks", {})
        existing = tasks.get(key)
        if existing:
            status = str(existing.get("status") or "")
            if status in ("RUNNING", "COMPLETED", "REUSED"):
                return {"claimed": False, "code": "ALREADY_ASSIGNED",
                        "task_id": existing.get("task_id"),
                        "workspace": existing.get("workspace"),
                        "status": status}
            if status in ("UNCERTAIN", "UNKNOWN", "RECOVERY_REQUIRED"):
                # No automatic replay of an unknown outcome: re-claiming would
                # turn an UNCERTAIN entry into a fresh RUNNING attempt.
                return {"claimed": False, "code": "UNCERTAIN_NOT_REPLAYABLE",
                        "task_id": existing.get("task_id"),
                        "workspace": existing.get("workspace"),
                        "status": status}
            if status in ("UNCERTAIN", "UNKNOWN", "RECOVERY_REQUIRED"):
                # No automatic replay of an unknown outcome: re-claiming would
                # turn an UNCERTAIN entry into a fresh RUNNING attempt.
                return {"claimed": False, "code": "UNCERTAIN_NOT_REPLAYABLE",
                        "task_id": existing.get("task_id"),
                        "workspace": existing.get("workspace"),
                        "status": status}
            existing.update({"status": "RUNNING", "batch_id": batch_id,
                             "claimed_at": hashing.now(),
                             "claim_id": existing.get("claim_id") or
                             uuid.uuid4().hex[:10],
                             "resumed": True})
            save(root, doc)
            return {"claimed": True, "code": "RESUMED",
                    "task_id": existing.get("task_id"),
                    "workspace": existing.get("workspace"),
                    "claim_id": existing["claim_id"]}
        entry = {
            "task_id": task_id,
            "batch_id": batch_id,
            "workspace": workspace,
            "status": "RUNNING",
            "claim_id": uuid.uuid4().hex[:10],
            "claimed_at": hashing.now(),
        }
        tasks[key] = entry
        save(root, doc)
        return {"claimed": True, "code": "CLAIMED", "task_id": task_id,
                "workspace": workspace, "claim_id": entry["claim_id"]}


def update(root, key: str, **fields) -> dict:
    with FileLock(Path(root) / "state" / "assignments.lock"):
        doc = load(root)
        entry = (doc.setdefault("tasks", {})).setdefault(key, {})
        entry.update(fields)
        entry["updated_at"] = hashing.now()
        save(root, doc)
        return dict(entry)


def mark_status(root, key: str, status: str, **fields) -> dict:
    return update(root, key, status=status, **fields)
