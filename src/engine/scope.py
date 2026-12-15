"""Precise task scope and session-resume scope enforcement.

No cross-task tool invocation and no cross-task/identity/session context reuse.
"""

from __future__ import annotations

import os
import re

_ABS_RE = re.compile(r"^(?:/|[A-Za-z]:[\\/]|\\\\)")


class ScopeError(ValueError):
    """Raised when an operation would cross a task/identity/session boundary."""


def safe_relative(value, label):
    """Normalise a task-declared relative path, rejecting any escape."""
    if not isinstance(value, str) or not value.strip():
        raise ScopeError("%s must be a non-empty string" % label)
    rel = value.strip().replace("\\", "/")
    if _ABS_RE.match(rel):
        raise ScopeError("%s must be relative, got %r" % (label, value))
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise ScopeError("%s contains a traversal or empty component: %r" % (label, value))
    return "/".join(parts)


def resolve_within(base_real, rel, label="path"):
    """Resolve ``rel`` under ``base_real``, refusing anything that escapes."""
    candidate = os.path.realpath(os.path.join(base_real, *rel.split("/")))
    if os.path.commonpath([base_real, candidate]) != base_real:
        raise ScopeError("%s escapes its base directory: %r" % (label, rel))
    return candidate


def validate_work_root(work_dir, allowed_roots, label="work_dir"):
    """Require an absolute work dir inside one configured allowed root."""
    if not isinstance(work_dir, str) or not work_dir.strip():
        raise ScopeError("%s must be declared" % label)
    resolved = os.path.realpath(os.path.abspath(work_dir))
    roots = [os.path.realpath(os.path.abspath(root)) for root in (allowed_roots or ())]
    if not roots:
        raise ScopeError("no allowed work roots configured")
    for root in roots:
        if resolved == root or resolved.startswith(root + os.sep):
            return resolved
    raise ScopeError("%s is outside the allowed roots: %r" % (label, work_dir))


def validate_tool_call(task_id, tool_call):
    """A tool call must be bound to exactly the dispatching task_id."""
    if not isinstance(tool_call, dict):
        raise ScopeError("tool_call must be a mapping")
    target = tool_call.get("task_id")
    if target != task_id:
        raise ScopeError(
            "cross-task tool call rejected: expected task_id=%r got %r" % (task_id, target)
        )
    return tool_call


def validate_resume_scope(task, session_record):
    """Resume only with the same task, same identity, same session_id."""
    for key in ("task_id", "agent_id", "session_id"):
        wanted = task.get(key)
        actual = session_record.get(key)
        if not wanted or wanted != actual:
            raise ScopeError(
                "resume scope mismatch on %s: task=%r session=%r"
                % (key, wanted, actual)
            )
    return session_record
