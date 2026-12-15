"""Coordination identifiers and the single identity tuple used by all adapters."""

from __future__ import annotations

import hashlib
import re

ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$"
ID_RE = re.compile(ID_PATTERN)
IDENTITY_FIELDS = (
    "leader_task_id", "plan_id", "step_id", "run_id", "attempt_id",
    "task_id", "client_id",
)
REQUIRED_TASK_FIELDS = (
    "task_id", "plan_id", "step_id", "run_id", "attempt_id", "client_id",
    "prompt", "inputs", "expected_artifacts",
)


class IdentityError(ValueError):
    pass


def require_id(value, field):
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise IdentityError("%s is not a valid coordination identifier" % field)
    return value


def validate_task(task):
    if not isinstance(task, dict):
        raise IdentityError("task must be a JSON object")
    missing = [name for name in REQUIRED_TASK_FIELDS if name not in task]
    if missing:
        raise IdentityError("missing task fields: %s" % ", ".join(missing))
    for name in ("task_id", "plan_id", "step_id", "run_id", "attempt_id", "client_id"):
        require_id(task[name], name)
    if not isinstance(task.get("prompt"), str) or not task["prompt"].strip():
        raise IdentityError("prompt must be non-empty text")
    if not isinstance(task.get("inputs"), list):
        raise IdentityError("inputs must be a list")
    if not isinstance(task.get("expected_artifacts"), list):
        raise IdentityError("expected_artifacts must be a list")
    budget = task.get("budget")
    if budget is not None and not isinstance(budget, dict):
        raise IdentityError("budget must be an object")
    return task


def identity(task):
    return {
        "leader_task_id": task.get("leader_task_id") or task["task_id"],
        "plan_id": task["plan_id"],
        "step_id": task["step_id"],
        "run_id": task["run_id"],
        "attempt_id": task["attempt_id"],
        "task_id": task["task_id"],
        "client_id": task["client_id"],
    }


def identity_key(task):
    """Stable key for idempotent state lookup; never used as a path directly."""
    canonical = "|".join(identity(task)[name] for name in IDENTITY_FIELDS)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def run_dir_name(task):
    """Readable, collision-resistant directory for one attempt."""
    digest = identity_key(task)[:20]
    readable = "%s__%s" % (task["run_id"], task["attempt_id"])
    readable = re.sub(r"[^A-Za-z0-9._-]+", "_", readable)
    return "%s__%s" % (readable[:90], digest)


def attempt_key(task):
    return "%s|%s|%s|%s|%s" % (
        task["task_id"], task["plan_id"], task["step_id"],
        task["run_id"], task["attempt_id"],
    )
