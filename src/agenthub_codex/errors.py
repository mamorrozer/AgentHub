"""Coded error type shared by the Codex deep-integration modules.

Every refusal carries a stable ``reason_code`` so the controller can decide
whether to fall back to another worker, ask the user, or stop.  No module in
this package raises a bare exception across a public boundary.
"""

from __future__ import annotations


class CodexError(RuntimeError):
    """A refused or failed Codex operation with a machine-readable reason."""

    def __init__(self, code, detail=None, *, evidence=None):
        super().__init__(detail or code)
        self.code = str(code)
        self.detail = detail
        self.evidence = dict(evidence or {})

    def as_dict(self):
        return {
            "ok": False,
            "reason_code": self.code,
            "detail": self.detail,
            "evidence": self.evidence,
        }


class AuthRefused(CodexError):
    pass


class RecursionRefused(CodexError):
    pass


class ContextRefused(CodexError):
    pass


class LaunchRefused(CodexError):
    pass


class ProtocolError(CodexError):
    pass
