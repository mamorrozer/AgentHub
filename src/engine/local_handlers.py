"""Local deterministic handlers for Dispatcher v0.2.1 (D01 fix).

D01 defect in v0.2: an L0 deterministic task could reach COMPLETED_LOCALLY
without executing anything.  This module implements a REAL sha256_file handler
with strict path scoping, existence/type checks, a verify pass and evidence
persisted under state/runs/<run_id>/.  Unimplemented handler types return
UNSUPPORTED and never enter a completion state.

No model process is launched here; all work is local standard-library I/O.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone

HANDLER_VERSION = "v0.2.1"
EVIDENCE_SCHEMA = "ah-dispatcher-v021-evidence/1"

# task_type -> locally implemented handler.  Any task_type not in this map
# (or any explicit unknown handler) is UNSUPPORTED, never COMPLETED_LOCALLY.
TASK_TYPE_HANDLERS = {
    "hash": "sha256_file",
}

_ABS_RE = re.compile(r"^(?:/|[A-Za-z]:[\\/])")


class HandlerError(ValueError):
    """Base class for local handler failures."""


class UnsupportedHandlerError(HandlerError):
    """The requested handler is not implemented."""


class PathScopeError(HandlerError):
    """The requested path escapes the task-declared allowlist / work_dir."""


class InputNotFoundError(HandlerError):
    """The declared input does not exist."""


class InputTypeError(HandlerError):
    """The declared input exists but is not a regular file."""


class VerificationError(HandlerError):
    """The verification pass did not agree with the first computation."""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _safe_rel(value, label):
    """Normalise a task-declared relative path, rejecting any escape."""
    if not isinstance(value, str) or not value.strip():
        raise PathScopeError("%s must be a non-empty string" % label)
    rel = value.strip().replace("\\", "/")
    if _ABS_RE.match(rel):
        raise PathScopeError("%s must be relative, got %r" % (label, value))
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise PathScopeError("%s contains a traversal or empty component: %r" % (label, value))
    return "/".join(parts)


def _resolve_within(base_real, rel):
    """Resolve rel under base_real; refuse anything that escapes base_real."""
    candidate = os.path.realpath(os.path.join(base_real, *rel.split("/")))
    if os.path.commonpath([base_real, candidate]) != base_real:
        raise PathScopeError("resolved path escapes work_dir: %r" % rel)
    return candidate


def _sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class Sha256FileHandler:
    """Compute a verified SHA-256 of one allowlisted file under work_dir."""

    handler_id = "sha256_file"
    version = HANDLER_VERSION

    def _scope(self, task, root):
        """Validate task-declared work_dir / allowlist / input; return paths."""
        if not isinstance(task, dict):
            raise PathScopeError("task must be a mapping")
        work_rel = _safe_rel(task.get("work_dir"), "work_dir")
        work_dir = os.path.realpath(os.path.join(root, *work_rel.split("/")))
        root_real = os.path.realpath(root)
        if os.path.commonpath([root_real, work_dir]) != root_real:
            raise PathScopeError("work_dir escapes dispatcher root: %r" % task.get("work_dir"))

        allowlist = task.get("allowlist")
        if not isinstance(allowlist, list) or not allowlist:
            raise PathScopeError("task must declare a non-empty allowlist")
        normalised = {_safe_rel(item, "allowlist entry") for item in allowlist}

        input_rel = _safe_rel(task.get("input"), "input")
        if input_rel not in normalised:
            raise PathScopeError(
                "input %r is not in the task allowlist" % task.get("input")
            )
        input_path = _resolve_within(work_dir, input_rel)
        return work_rel, sorted(normalised), input_rel, input_path

    def execute(self, task, root, run_id, runs_dir):
        """Execute, verify and persist evidence. Always returns a result dict."""
        run_id = os.path.basename(str(run_id or "").strip()) if run_id else "unknown-run"
        try:
            work_rel, allowlist, input_rel, input_path = self._scope(task, root)
            if not os.path.exists(input_path):
                raise InputNotFoundError("input file does not exist: %r" % input_rel)
            if not os.path.isfile(input_path):
                raise InputTypeError("input is not a regular file: %r" % input_rel)

            digest1 = _sha256_of(input_path)
            size = os.path.getsize(input_path)
            # Verification pass: recompute independently and require agreement.
            digest2 = _sha256_of(input_path)
            if digest1 != digest2 or size != os.path.getsize(input_path):
                raise VerificationError("sha256 verification pass did not agree")

            evidence_dir = os.path.join(os.path.abspath(runs_dir), run_id)
            os.makedirs(evidence_dir, exist_ok=True)
            evidence_path = os.path.join(evidence_dir, "evidence.json")
            ts = _now()
            evidence = {
                "schema": EVIDENCE_SCHEMA,
                "status": "SUCCESS",
                "verified": True,
                "handler": self.handler_id,
                "handler_version": self.version,
                "task_id": task.get("task_id"),
                "run_id": run_id,
                "input": input_rel,
                "input_abs": input_path,
                "work_dir": work_rel,
                "allowlist": allowlist,
                "size": size,
                "sha256": digest1,
                "timestamp": ts,
                "method": "hashlib.sha256 / 65536-byte chunks, recomputed for verification",
            }
            with open(evidence_path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(evidence, fh, ensure_ascii=False, indent=2, sort_keys=True)
            return {
                "status": "SUCCESS",
                "verified": True,
                "handler": self.handler_id,
                "handler_version": self.version,
                "task_id": task.get("task_id"),
                "run_id": run_id,
                "input": input_rel,
                "size": size,
                "sha256": digest1,
                "timestamp": ts,
                "evidence_path": os.path.relpath(evidence_path, root),
                "error_code": None,
                "error_summary": None,
            }
        except HandlerError as exc:
            return self._failure(exc.__class__.__name__, str(exc), run_id, task)

    def _failure(self, code, summary, run_id, task):
        return {
            "status": "FAILED",
            "verified": False,
            "handler": self.handler_id,
            "handler_version": self.version,
            "task_id": task.get("task_id") if isinstance(task, dict) else None,
            "run_id": run_id,
            "input": task.get("input") if isinstance(task, dict) else None,
            "size": None,
            "sha256": None,
            "timestamp": _now(),
            "evidence_path": None,
            "error_code": code,
            "error_summary": summary,
        }


_HANDLERS = {Sha256FileHandler.handler_id: Sha256FileHandler()}


def get_handler(name):
    """Return an implemented handler, or raise UNSUPPORTED."""
    if not isinstance(name, str) or name not in _HANDLERS:
        raise UnsupportedHandlerError(
            "handler %r is not implemented; supported: %s"
            % (name, ", ".join(sorted(_HANDLERS)))
        )
    return _HANDLERS[name]


def execute_local(task, root, run_id, runs_dir):
    """Dispatch a local deterministic task to a real handler.

    Resolution order: explicit task['handler'], else task_type -> handler map.
    An unimplemented handler / task_type returns UNSUPPORTED and must never be
    reported as COMPLETED_LOCALLY by the caller.
    """
    if not isinstance(task, dict):
        return {
            "status": "UNSUPPORTED",
            "verified": False,
            "handler": None,
            "handler_version": HANDLER_VERSION,
            "task_id": None,
            "run_id": run_id,
            "input": None,
            "size": None,
            "sha256": None,
            "timestamp": _now(),
            "evidence_path": None,
            "error_code": "INVALID_TASK",
            "error_summary": "task must be a mapping",
        }
    name = task.get("handler") or TASK_TYPE_HANDLERS.get(str(task.get("task_type", "")))
    try:
        handler = get_handler(name)
    except UnsupportedHandlerError as exc:
        return {
            "status": "UNSUPPORTED",
            "verified": False,
            "handler": name,
            "handler_version": HANDLER_VERSION,
            "task_id": task.get("task_id"),
            "run_id": run_id,
            "input": task.get("input"),
            "size": None,
            "sha256": None,
            "timestamp": _now(),
            "evidence_path": None,
            "error_code": exc.__class__.__name__,
            "error_summary": str(exc),
        }
    return handler.execute(task, root, run_id, runs_dir)
