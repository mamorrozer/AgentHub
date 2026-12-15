# -*- coding: utf-8 -*-
"""Exclusive file ownership for parallel collaboration steps.

Planning-time: two steps that are not ordered by the DAG may not own overlapping
paths.  Runtime: every launch must claim its paths first; a claim held by another
live step fails closed (``FILE_OWNERSHIP_CONFLICT``) instead of letting two
clients write the same file.  Artifacts written outside the claim are also
rejected (``ARTIFACT_OUTSIDE_OWNERSHIP``).
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from l04_collab.state import k08_dir, now, read_json, write_json_atomic


class OwnershipError(ValueError):
    pass


THREAD_LOCK = threading.RLock()
_LOCK_WAIT_SECONDS = 8.0
_STALE_SECONDS = 12.0


def normalize_path(value: str) -> str:
    rel = str(value or "").strip().replace("\\", "/")
    while rel.endswith("/"):
        rel = rel[:-1]
    if not rel or rel.startswith("/") or ":" in rel:
        raise OwnershipError("ownership path must be a relative POSIX path: %r" % value)
    parts = [p for p in rel.split("/") if p]
    if any(p in ("..", ".") for p in parts):
        raise OwnershipError("ownership path cannot escape the project: %r" % value)
    return "/".join(parts)


def overlaps(left: str, right: str) -> bool:
    a, b = normalize_path(left), normalize_path(right)
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def covers(owns: list[str], artifact: str) -> bool:
    art = normalize_path(artifact)
    for owner in owns:
        norm = normalize_path(owner)
        if art == norm or art.startswith(norm + "/"):
            return True
    return False


def _closure(steps: list[dict]) -> dict[str, set[str]]:
    by_id = {s["step_id"]: s for s in steps}
    cache: dict[str, set[str]] = {}

    def ancestors(sid: str) -> set[str]:
        if sid in cache:
            return cache[sid]
        out: set[str] = set()
        for dep in by_id[sid].get("depends_on") or []:
            if dep in by_id:
                out.add(dep)
                out |= ancestors(dep)
        cache[sid] = out
        return out

    for sid in by_id:
        ancestors(sid)
    return cache


def unrelated(closure: dict[str, set[str]], left: str, right: str) -> bool:
    return left not in closure.get(right, set()) and right not in closure.get(left, set())


def _owned(step: dict) -> list[str]:
    return list(step.get("owns") or (step.get("k08") or {}).get("owns") or [])


def validate_plan(steps: list[dict]) -> list[dict]:
    """Raise OwnershipError on overlapping ownership between concurrent steps."""
    closure = _closure(steps)
    problems = []
    for idx, step in enumerate(steps):
        owns = [normalize_path(p) for p in _owned(step)]
        if not owns:
            problems.append("%s declares no owned paths" % step["step_id"])
        for artifact in step.get("expected_artifacts") or []:
            if not covers(owns, artifact):
                problems.append("%s expected artifact %r is outside its ownership %s"
                                % (step["step_id"], artifact, owns))
        for other in steps[idx + 1:]:
            if unrelated(closure, step["step_id"], other["step_id"]):
                for a in owns:
                    for b in [normalize_path(p) for p in _owned(other)]:
                        if overlaps(a, b):
                            problems.append("parallel ownership conflict: %s owns %s, %s owns %s"
                                            % (step["step_id"], a, other["step_id"], b))
    if problems:
        raise OwnershipError("; ".join(problems))
    return problems


# ------------------------------------------------------------------- runtime
def _lock_path(project) -> Path:
    return k08_dir(project) / "ownership.lock"


def _file_lock(project, timeout: float = _LOCK_WAIT_SECONDS):
    target = _lock_path(project)
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            return
        except FileExistsError:
            try:
                if time.time() - target.stat().st_mtime > _STALE_SECONDS:
                    target.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() > deadline:
                raise OwnershipError("ownership lock timeout: %s" % target)
            time.sleep(0.02)


def _unlock(project) -> None:
    try:
        _lock_path(project).unlink(missing_ok=True)
    except OSError:
        pass


def _claims_path(project) -> Path:
    return k08_dir(project) / "ownership.json"


def _read_claims(project) -> dict:
    return read_json(_claims_path(project), {"schema": "agenthub.k08.ownership/1", "claims": []})


def claim(project, step_id: str, paths: list[str], *, attempt: int) -> dict:
    """Claim the step's paths.  Returns ok/conflict; never blocks silently."""
    norm = [normalize_path(p) for p in paths]
    with THREAD_LOCK:
        _file_lock(project)
        try:
            doc = _read_claims(project)
            live = [c for c in doc.get("claims") or []
                    if c.get("step_id") != step_id]
            for existing in live:
                for mine in norm:
                    for theirs in existing.get("paths") or []:
                        if overlaps(mine, theirs):
                            return {"ok": False, "code": "FILE_OWNERSHIP_CONFLICT",
                                    "held_by": existing.get("step_id"),
                                    "held_paths": existing.get("paths"),
                                    "conflict": {"mine": mine, "theirs": theirs}}
            doc["claims"] = [c for c in doc.get("claims") or [] if c.get("step_id") != step_id]
            doc["claims"].append({"step_id": step_id, "paths": norm,
                                  "attempt": int(attempt), "at": now()})
            write_json_atomic(_claims_path(project), doc)
            return {"ok": True, "code": "OWNERSHIP_CLAIMED", "paths": norm}
        finally:
            _unlock(project)


def release(project, step_id: str) -> None:
    with THREAD_LOCK:
        _file_lock(project)
        try:
            doc = _read_claims(project)
            doc["claims"] = [c for c in doc.get("claims") or [] if c.get("step_id") != step_id]
            write_json_atomic(_claims_path(project), doc)
        finally:
            _unlock(project)


def active_claims(project) -> list[dict]:
    return list(_read_claims(project).get("claims") or [])


def check_artifacts(step: dict, artifacts: list[dict]) -> list[str]:
    owns = step.get("owns") or list((step.get("k08") or {}).get("owns") or [])
    violations = []
    for artifact in artifacts:
        path = str((artifact or {}).get("path") or "")
        if path and not covers(owns, path):
            violations.append(path)
    return violations

