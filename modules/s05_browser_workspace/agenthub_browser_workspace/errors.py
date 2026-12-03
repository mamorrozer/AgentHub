"""Structured errors shared by the Python layer and the node bridge.

Codes are stable; the bridge returns the same code strings inside
``{"error": {"code": ...}}`` payloads so a caller can branch on one vocabulary.
"""
from __future__ import annotations

from typing import Any, Dict, Optional


class ErrorCode(object):
    INVALID_INPUT = "INVALID_INPUT"
    TASK_NOT_FOUND = "WS_NOT_FOUND"
    WS_EXISTS = "WS_EXISTS"
    WS_LIMIT = "WS_LIMIT"
    BRIDGE_DOWN = "BRIDGE_DOWN"
    BRIDGE_TIMEOUT = "BRIDGE_TIMEOUT"
    PAUSED = "PAUSED"
    STOPPED = "STOPPED"
    POLICY_BLOCKED = "POLICY_BLOCKED"
    PATH_NOT_AUTHORIZED = "PATH_NOT_AUTHORIZED"
    PROFILE_NOT_ALLOWED = "PROFILE_NOT_ALLOWED"
    DISPLAY_NOT_FOUND = "DISPLAY_NOT_FOUND"
    UNSUPPORTED = "UNSUPPORTED"
    INTERNAL = "INTERNAL"
    # Passed through from K06 unchanged:
    TIMEOUT = "TIMEOUT"
    NETWORK = "NETWORK"
    ELEMENT_NOT_FOUND = "ELEMENT_NOT_FOUND"
    STALE_REF = "STALE_REF"
    BROWSER_CRASH = "BROWSER_CRASH"
    BROWSER_LAUNCH = "BROWSER_LAUNCH"
    BROWSER_ERROR = "BROWSER_ERROR"


class WorkspaceError(Exception):
    def __init__(self, code: str, message: str, *, details: Optional[Dict[str, Any]] = None,
                 hint: Optional[str] = None, retriable: bool = False):
        Exception.__init__(self, message)
        self.code = code
        self.message = message
        self.details = details
        self.hint = hint
        self.retriable = bool(retriable)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": False,
            "error": {
                "code": self.code,
                "message": self.message,
                "retriable": self.retriable,
                "hint": self.hint,
                "details": self.details,
            },
        }

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "WorkspaceError(%s: %s)" % (self.code, self.message)


def coerce_error(err: Any) -> WorkspaceError:
    """Turn a bridge error payload or arbitrary exception into WorkspaceError."""
    if isinstance(err, WorkspaceError):
        return err
    if isinstance(err, dict) and isinstance(err.get("error"), dict):
        payload = err["error"]
        return WorkspaceError(
            str(payload.get("code") or ErrorCode.INTERNAL),
            str(payload.get("message") or ""),
            details=payload.get("details"),
            hint=payload.get("hint"),
            retriable=bool(payload.get("retriable")),
        )
    return WorkspaceError(ErrorCode.INTERNAL, str(err))
