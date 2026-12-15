"""Fail-closed launch interface; no backend is currently approved for execution.

This module supplies validation and a denial backend, not a sandbox or an
identity authority. Do not infer independent authentication from its output.
"""
from dataclasses import dataclass
import hashlib
import hmac
import os


@dataclass(frozen=True)
class LaunchRequest:
    plan_id: str
    step_id: str
    attempt_id: str
    run_id: str
    prompt: str
    prompt_sha256: str
    cwd: str


class BlockedIsolationBackend:
    """Concrete backend which cannot stage files, spawn processes, or grant access."""

    def launch(self, request):
        return {"reason": "OS_ISOLATION_UNAVAILABLE", "process_started": False,
                "pid": None, "binding": (request.plan_id, request.step_id,
                                           request.attempt_id, request.run_id)}


def controlled_launch(request, backend):
    """Validate immutable input then deny; no arbitrary backend is trusted here."""
    if not isinstance(request, LaunchRequest):
        raise TypeError("LaunchRequest required")
    binding = (request.plan_id, request.step_id, request.attempt_id, request.run_id)
    def blocked(reason):
        return {"reason": reason, "process_started": False, "pid": None,
                "binding": binding}
    if any(not isinstance(x, str) or not x.strip() for x in binding):
        return blocked("BINDING_MISSING")
    if not isinstance(request.prompt, str) or not isinstance(request.prompt_sha256, str):
        return blocked("PROMPT_INVALID")
    actual = hashlib.sha256(request.prompt.encode('utf-8')).hexdigest()
    if not hmac.compare_digest(actual, request.prompt_sha256):
        return blocked("PROMPT_HASH_MISMATCH")
    if not isinstance(request.cwd, str) or not os.path.isdir(request.cwd):
        return blocked("WORKDIR_INVALID")
    # Exact type check prevents caller-supplied implementations from being
    # mistaken for an independently verified security boundary.
    if type(backend) is not BlockedIsolationBackend:
        return blocked("BACKEND_UNTRUSTED")
    return backend.launch(request)
