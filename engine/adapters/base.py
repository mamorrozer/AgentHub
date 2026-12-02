"""Adapter contract for Dispatcher v0.2.

Every adapter method returns the same normalized result shape so callers never
need to know which backend produced it.  Status vocabulary:

    READY              usable, verified against a real client (never faked)
    BLOCKED            prerequisite missing (e.g. WB-01 canary UNKNOWN)
    UNKNOWN            cannot be verified by read-only probe
    MANUAL_REQUIRED    no programmatic entry point; human action required
    UNSUPPORTED        capability not implemented by this adapter

This build must not perform any real model invocation.  Adapters therefore only
perform *read-only* probes and always decline dispatch with an honest status.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod

# Unified return fields required by DISPATCHER_V02_SPEC.md section 1.
RESULT_FIELDS = (
    "status",
    "adapter_id",
    "client_version",
    "model_id",
    "session_id",
    "run_id",
    "evidence_paths",
    "error_code",
    "error_summary",
)

# Redaction is applied to any free-form text before it is logged or returned in
# error_summary.  We never read real secrets; this is defence in depth.
_SECRET_KEY_RE = re.compile(
    r"(?i)\b(token|passwd|password|pwd|secret|cookie|authorization|auth[_-]?token|"
    r"api[_-]?key|apikey|access[_-]?key|session[_-]?key|bearer|credential|private[_-]?key)\b"
)
_KV_RE = re.compile(
    r"(?i)(?P<key>\b(?:token|passwd|password|pwd|secret|cookie|authorization|"
    r"auth[_-]?token|api[_-]?key|apikey|access[_-]?key|session[_-]?key|bearer|"
    r"credential|private[_-]?key)\b)\s*[:=]\s*(?P<val>[\"']?[^\s,;&\"'}]+[\"']?)"
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{6,}")
# Only unmistakable credential shapes are masked. Generic long identifiers
# (model ids, sha256 digests, paths) must stay readable for evidence logs.
_OBVIOUS_TOKEN_RE = re.compile(
    r"(?i)\b(?:sk|api|secret|token|gh[pousr]|xox[baprs])[-_][A-Za-z0-9_-]{16,}\b"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
    r"|\bAKIA[0-9A-Z]{16}\b"
)

_MASK = "[REDACTED]"


def redact(value):
    """Redact secret-looking material from str/list/dict inputs (recursive)."""
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if not isinstance(value, str):
        return value
    text = _KV_RE.sub(lambda m: f"{m.group('key')}={_MASK}", value)
    text = _BEARER_RE.sub(f"Bearer {_MASK}", text)
    return _OBVIOUS_TOKEN_RE.sub(_MASK, text)


def make_result(
    status,
    adapter_id,
    client_version=None,
    model_id=None,
    session_id=None,
    run_id=None,
    evidence_paths=None,
    error_code=None,
    error_summary=None,
):
    """Build a normalized adapter result with exactly the contract fields."""
    result = {
        "status": status,
        "adapter_id": adapter_id,
        "client_version": client_version,
        "model_id": model_id,
        "session_id": session_id,
        "run_id": run_id,
        "evidence_paths": list(evidence_paths or []),
        "error_code": error_code,
        "error_summary": redact(error_summary) if error_summary else None,
    }
    # Guard against accidental extra/missing fields.
    assert tuple(result.keys()) == RESULT_FIELDS
    return result


class AgentAdapter(ABC):
    """Abstract base implementing the v0.2 adapter contract.

    Subclasses declare an honest ``capability_status`` and override only the
    methods they can actually support; the rest inherit honest UNSUPPORTED /
    MANUAL_REQUIRED responses.
    """

    adapter_id = "base"
    client_version = None
    capability_status = "UNKNOWN"
    # Explicit provenance bit.  Never infer realness from adapter_id text.
    is_mock_adapter = False

    def launch_evidence(self, run_id):
        """Return verified process-launch evidence, or None for mock adapters."""
        return None

    def _result(self, **kwargs):
        kwargs.setdefault("adapter_id", self.adapter_id)
        kwargs.setdefault("client_version", self.client_version)
        return make_result(**kwargs)

    def _unsupported(self, method, reason):
        return self._result(
            status="UNSUPPORTED",
            error_code="CAPABILITY_UNSUPPORTED",
            error_summary=f"{method}: {reason}",
        )

    @abstractmethod
    def probe(self) -> dict:
        """Read-only capability/liveness probe. No model invocation."""

    def capabilities(self) -> dict:
        """Return a capability map with honest status per operation."""
        return {
            "adapter_id": self.adapter_id,
            "client_version": self.client_version,
            "status": self.capability_status,
            "support": {m: "UNSUPPORTED" for m in _CONTRACT_METHODS},
        }

    def ensure_session(self, task: dict) -> dict:
        return self._unsupported("ensure_session", "session creation not available")

    def dispatch(self, task: dict) -> dict:
        return self._unsupported("dispatch", "model dispatch not available")

    def watch(self, run_id: str) -> dict:
        return self._unsupported("watch", "no live run supervision")

    def status(self, run_id: str) -> dict:
        return self._unsupported("status", "no run status source")

    def cancel(self, run_id: str) -> dict:
        return self._unsupported("cancel", "no cancellable run")

    def transcript(self, run_id: str) -> dict:
        return self._unsupported("transcript", "no transcript source")


_CONTRACT_METHODS = (
    "probe",
    "capabilities",
    "ensure_session",
    "dispatch",
    "watch",
    "status",
    "cancel",
    "transcript",
)
