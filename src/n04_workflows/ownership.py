# -*- coding: utf-8 -*-
"""Independent task workspaces and hard file ownership.

Ownership is checked *before* the L04 Controller starts a step.  A task may
write:

* paths declared in its own ``owned_files`` (glob patterns);
* task-private scratch paths ``inputs/**`` and ``results/**``;
* the runtime paths ``.agenthub_personal/**``, ``workflow.json``,
  ``RESULT.json``, ``REPORT.md``.

Everything else is a read-only frozen baseline.  A dependent task may read the
upstream baseline but must not silently rewrite it: it either owns the file or
adds a new one.
"""
from __future__ import annotations

import fnmatch
import json
from pathlib import Path

PRIVATE_PREFIXES = ("inputs/", "results/", ".agenthub_personal/")
PRIVATE_FILES = {"workflow.json", "RESULT.json", "REPORT.md", "task.json"}
FORBIDDEN_PARTS = ("..",)


class OwnershipViolation(ValueError):
    pass


def normalize(path: str) -> str:
    value = str(path or "").replace("\\", "/").strip()
    while value.startswith("./"):
        value = value[2:]
    return value


def is_private(path: str) -> bool:
    rel = normalize(path)
    if rel in PRIVATE_FILES:
        return True
    return any(rel.startswith(prefix) for prefix in PRIVATE_PREFIXES)


def is_owned(task: dict, path: str) -> bool:
    rel = normalize(path)
    for pattern in task.get("owned_files") or []:
        if fnmatch.fnmatch(rel, normalize(pattern)):
            return True
    return False


def _safe(rel: str, task_id: str):
    if not rel or rel.startswith("/") or any(part in FORBIDDEN_PARTS
                                             for part in rel.split("/")):
        raise OwnershipViolation("%s: unsafe path %r" % (task_id, rel))
    if ":" in rel:
        raise OwnershipViolation("%s: drive path is not project-relative: %r"
                                 % (task_id, rel))


def _paths_in_workflow(workflow: dict) -> list:
    paths = []
    for action in workflow.get("actions") or []:
        if action.get("path"):
            paths.append(action["path"])
    for track in workflow.get("tracks") or []:
        for action in track.get("actions") or []:
            if action.get("path"):
                paths.append(action["path"])
        paths.extend(track.get("artifacts") or [])
    for step in workflow.get("steps") or []:
        for action in step.get("actions") or []:
            if action.get("path"):
                paths.append(action["path"])
        paths.extend(step.get("expected_artifacts") or [])
    paths.extend((workflow.get("verify") or {}).get("log_artifacts") or [])
    review = workflow.get("review") or {}
    paths.extend(review.get("targets") or [])
    for action in review.get("post_actions") or []:
        if action.get("path"):
            paths.append(action["path"])
    return paths


def validate_task(task: dict, workflow: dict) -> dict:
    """Return a report, or raise for the first violation (fail closed)."""
    task_id = str(task.get("task_id") or "?")
    checked = []
    for raw in _paths_in_workflow(workflow):
        rel = normalize(raw)
        _safe(rel, task_id)
        if is_private(rel) or is_owned(task, rel):
            checked.append({"path": rel, "allowed": True,
                            "reason": "owned" if is_owned(task, rel) else "task-private"})
            continue
        checked.append({"path": rel, "allowed": False, "reason": "read-only baseline"})
        raise OwnershipViolation(
            "%s: %s is a read-only baseline path; declare it in owned_files or "
            "write it under results/" % (task_id, rel))
    return {"schema": "n04.ownership-check/1", "task_id": task_id,
            "checked": checked, "ok": True}


def validate_batch(tasks: list[dict]) -> dict:
    """No two tasks may own the same non-private file in the same batch."""
    owners = {}
    for task in tasks:
        for pattern in task.get("owned_files") or []:
            rel = normalize(pattern)
            if is_private(rel):
                continue
            owners.setdefault(rel, []).append(str(task.get("task_id")))
    clashes = {path: names for path, names in owners.items() if len(set(names)) > 1}
    if clashes:
        raise OwnershipViolation("duplicate ownership in batch: %s"
                                 % json.dumps(clashes, ensure_ascii=False))
    return {"schema": "n04.batch-ownership/1", "owners": owners, "ok": True,
            "files": len(owners)}


def owner_of(tasks: list[dict], path: str) -> str:
    rel = normalize(path)
    for task in tasks:
        if is_owned(task, rel):
            return str(task.get("task_id"))
    return ""
