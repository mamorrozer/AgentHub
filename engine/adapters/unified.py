"""Stable v0.3.0 facade shared by AgentAdapter and ClientAdapter backends.

The existing adapters intentionally keep their v0.2.x methods so plans and
local tools remain source compatible. New orchestration code should use this
facade: lifecycle state stays in ``status`` and the unmodified backend record
is retained in ``data`` for audit.
"""

from __future__ import annotations

import re

from adapters.base import redact

SCHEMA = "agenthub.adapter-result/1"
OPERATIONS = (
    "discover", "health_check", "capabilities", "ensure_session", "launch",
    "dispatch", "watch", "poll", "status", "cancel", "resume",
    "transcript", "get_result", "reconcile",
)
IDENTIFIERS = (
    "leader_task_id", "plan_id", "step_id", "run_id", "attempt_id",
    "client_id", "session_id",
)
RESULT_FIELDS = (
    "schema", "operation", "status", "adapter_id", "client_id",
    "client_version", "model_id", "leader_task_id", "plan_id", "step_id",
    "run_id", "attempt_id", "session_id", "evidence", "error_code",
    "error_summary", "data",
)
CAPABILITY_STATUSES = frozenset({
    "SUPPORTED", "UNSUPPORTED", "NOT_VERIFIED", "BLOCKED", "MANUAL_REQUIRED",
})

_ALIASES = {
    "discover": ("discover", "probe"),
    "health_check": ("health_check", "probe"),
}
_NO_ERROR = {"SUPPORTED", "READY", "RESULT_READY", "COMPLETED", "ACCEPTED",
             "RUNNING", "CANCELLED", "UNKNOWN", "NOT_VERIFIED"}
_SENSITIVE_KEY = re.compile(
    r"(?i)(?:^|[_-])(token|passwd|password|pwd|secret|cookie|authorization|"
    r"auth|api[_-]?key|apikey|access[_-]?key|session[_-]?key|bearer|"
    r"credential|private[_-]?key)(?:$|[_-])"
)


def _safe_data(value):
    """Preserve ordinary result data while dropping secret-bearing fields by key."""
    if isinstance(value, dict):
        return {key: _safe_data(item) for key, item in value.items()
                if isinstance(key, str) and not _SENSITIVE_KEY.search(key)}
    if isinstance(value, (list, tuple)):
        return [_safe_data(item) for item in value]
    return redact(value)


def _client_version(adapter):
    value = getattr(adapter, "client_version", None)
    if value is not None:
        return value
    config = getattr(adapter, "config", None)
    return config.get("version") if isinstance(config, dict) else None


def _source_operation(adapter, operation):
    for name in _ALIASES.get(operation, (operation,)):
        method = getattr(adapter, name, None)
        if callable(method):
            return method
    return None


def _declared_status(adapter, operation):
    method = getattr(adapter, "capabilities", None)
    if not callable(method):
        return None
    try:
        caps = method()
    except Exception:
        return "NOT_VERIFIED"
    if not isinstance(caps, dict):
        return None
    support = caps.get("support")
    if not isinstance(support, dict):
        return None
    for name in _ALIASES.get(operation, (operation,)):
        if name in support:
            return _capability_status(support[name])
    return None


def _capability_status(value):
    if not isinstance(value, str):
        return "NOT_VERIFIED"
    value = value.upper()
    if value == "READY":
        return "SUPPORTED"
    if value in CAPABILITY_STATUSES:
        return value
    if value == "UNKNOWN":
        return "NOT_VERIFIED"
    return "NOT_VERIFIED"


def _error_code(raw, status):
    existing = raw.get("error_code")
    if isinstance(existing, str) and existing:
        return existing.upper()
    if status in _NO_ERROR:
        return None
    reason = raw.get("reason")
    if isinstance(reason, str) and reason:
        candidate = "".join(ch if ch.isalnum() else "_" for ch in reason.upper()).strip("_")
        if candidate and candidate.replace("_", "").isalnum() and len(candidate) <= 64:
            return candidate
    if status == "UNSUPPORTED":
        return "CAPABILITY_UNSUPPORTED"
    if status == "MANUAL_REQUIRED":
        return "MANUAL_ACTION_REQUIRED"
    return "CLIENT_OPERATION_FAILED"


class UnifiedAdapter:
    """Expose a consistent operation and result contract over a legacy adapter."""

    def __init__(self, adapter):
        self.backend = adapter
        self.adapter_id = getattr(adapter, "adapter_id", None) or getattr(adapter, "client_id", "unknown")
        self.client_id = getattr(adapter, "client_id", None) or self.adapter_id

    def __getattr__(self, name):
        # PlanRunner still needs its gate and trusted-process evidence hooks;
        # these are adapter internals, not client lifecycle operations.
        return getattr(self.backend, name)

    def _envelope(self, operation, raw, identity=None):
        payload = raw
        details = raw if isinstance(raw, dict) else {}
        state = details.get("status", details.get("state", "UNKNOWN"))
        state = state.upper() if isinstance(state, str) else "UNKNOWN"
        if (operation in {"poll", "watch"}
                and details.get("completion_status") == "NOT_VERIFIED"):
            state = "NOT_VERIFIED"
        info = identity if isinstance(identity, dict) else {}
        values = {
            "schema": SCHEMA,
            "operation": operation,
            "status": state,
            "adapter_id": self.adapter_id,
            "client_id": self.client_id,
            "client_version": _client_version(self.backend),
            "model_id": details.get("model_id") or details.get("model_reported") or details.get("observed_model"),
            "evidence": [],
            "error_code": _error_code(details, state),
            "error_summary": redact(details.get("error_summary") or details.get("reason")),
            "data": _safe_data(payload),
        }
        for key in IDENTIFIERS:
            values[key] = info.get(key) or details.get(key)
        values["client_id"] = info.get("client_id") or details.get("client_id") or self.client_id
        evidence = details.get("evidence_paths")
        if not isinstance(evidence, list):
            evidence = details.get("evidence") if isinstance(details.get("evidence"), list) else []
        values["evidence"] = [
            {"path": item, "sha256": None, "verified": False}
            for item in evidence if isinstance(item, str)
        ]
        # An explicit caller identity is authoritative for the operation context.
        for key in IDENTIFIERS:
            if key in info:
                values[key] = info[key]
        return {key: values[key] for key in RESULT_FIELDS}

    def call(self, operation, *args, identity=None, **kwargs):
        if operation not in OPERATIONS:
            raise ValueError("Unknown adapter operation: %s" % operation)
        method = _source_operation(self.backend, operation)
        declared = _declared_status(self.backend, operation)
        if declared in {"UNSUPPORTED", "BLOCKED", "MANUAL_REQUIRED"}:
            summary = ("%s is %s according to the adapter capability map"
                       % (operation, declared.lower()))
            return self._envelope(operation, {"status": declared,
                                               "error_summary": summary,
                                               "error_code": {
                                                   "UNSUPPORTED": "CAPABILITY_UNSUPPORTED",
                                                   "BLOCKED": "CAPABILITY_BLOCKED",
                                                   "MANUAL_REQUIRED": "MANUAL_ACTION_REQUIRED",
                                               }[declared]}, identity)
        if method is None:
            return self._envelope(operation, {
                "status": "UNSUPPORTED", "error_code": "CAPABILITY_UNSUPPORTED",
                "error_summary": "%s is not implemented" % operation,
            }, identity)
        try:
            raw = method(*args, **kwargs)
        except Exception as exc:  # preserve failure as evidence; never claim success
            raw = {"status": "ERROR", "error_code": "CLIENT_EXCEPTION",
                   "error_summary": "%s: %s" % (type(exc).__name__, exc)}
        return self._envelope(operation, raw, identity)

    def dispatch_artifact(self, task, run_id, prompt, timeout=None):
        """PlanRunner's legacy artifact entry, enveloped as one dispatch call."""
        method = getattr(self.backend, "dispatch_artifact", None)
        identity = {
            "leader_task_id": task.get("leader_task_id"),
            "plan_id": task.get("plan_id"),
            "step_id": task.get("plan_step"),
            "run_id": run_id,
            "attempt_id": task.get("attempt_id"),
            "client_id": self.client_id,
            "session_id": task.get("session_id"),
        }
        if not callable(method):
            return self._envelope("dispatch", {"status": "UNSUPPORTED",
                                                "error_code": "CAPABILITY_UNSUPPORTED"}, identity)
        try:
            raw = method(task, run_id, prompt, timeout=timeout)
        except Exception as exc:
            raw = {"status": "ERROR", "error_code": "CLIENT_EXCEPTION",
                   "error_summary": "%s: %s" % (type(exc).__name__, exc)}
        return self._envelope("dispatch", raw, identity)

    def capabilities(self):
        try:
            raw = self.backend.capabilities()
        except Exception as exc:
            raw = {"status": "NOT_VERIFIED", "error": type(exc).__name__}
        explicit = raw.get("support", {}) if isinstance(raw, dict) else {}
        operations = {}
        for operation in OPERATIONS:
            declared = explicit.get(operation)
            if declared is not None:
                operations[operation] = _capability_status(declared)
                continue
            operations[operation] = (
                "SUPPORTED" if _source_operation(self.backend, operation) is not None
                else "UNSUPPORTED"
            )
        status = _capability_status(raw.get("status") if isinstance(raw, dict) else None)
        return {
            "schema": "agenthub.adapter-capabilities/1",
            "adapter_id": self.adapter_id,
            "client_id": self.client_id,
            "client_version": _client_version(self.backend),
            "status": status,
            "operations": operations,
            "data": _safe_data(raw),
        }

    # Named methods make the contract discoverable to static inspection and
    # callers while keeping invocation argument handling centralized.
    def discover(self, *args, **kwargs): return self.call("discover", *args, **kwargs)
    def health_check(self, *args, **kwargs): return self.call("health_check", *args, **kwargs)
    def ensure_session(self, *args, **kwargs): return self.call("ensure_session", *args, **kwargs)
    def launch(self, *args, **kwargs): return self.call("launch", *args, **kwargs)
    def dispatch(self, *args, **kwargs): return self.call("dispatch", *args, **kwargs)
    def watch(self, *args, **kwargs): return self.call("watch", *args, **kwargs)
    def poll(self, *args, **kwargs): return self.call("poll", *args, **kwargs)
    def status(self, *args, **kwargs): return self.call("status", *args, **kwargs)
    def cancel(self, *args, **kwargs): return self.call("cancel", *args, **kwargs)
    def resume(self, *args, **kwargs): return self.call("resume", *args, **kwargs)
    def transcript(self, *args, **kwargs): return self.call("transcript", *args, **kwargs)
    def get_result(self, *args, **kwargs): return self.call("get_result", *args, **kwargs)
    def reconcile(self, *args, **kwargs): return self.call("reconcile", *args, **kwargs)

