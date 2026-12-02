"""OpenCode CLI adapter — honest UNKNOWN / UNSUPPORTED.

A read-only PATH check may report whether a binary is present, but that does
NOT confirm a usable model identity or quota.  This subtask must not perform a
real model invocation, so dispatch always reports UNSUPPORTED.  No credentials
are read; no process is launched.
"""

from __future__ import annotations

import shutil

from .base import AgentAdapter

_UNKNOWN_SUMMARY = (
    "OpenCode client/model availability cannot be confirmed by read-only probe "
    "in this build; no live model call was performed."
)


class OpenCodeAdapter(AgentAdapter):
    adapter_id = "opencode-cli"
    client_version = None
    capability_status = "UNKNOWN"

    def _binary_found(self) -> bool:
        # shutil.which is read-only and never executes the target.
        return shutil.which("opencode") is not None

    def probe(self) -> dict:
        found = self._binary_found()
        return self._result(
            status="UNKNOWN",
            model_id=None,
            error_code="MODEL_AVAILABILITY_UNKNOWN",
            error_summary=(
                _UNKNOWN_SUMMARY
                + (" Binary found on PATH." if found else " Binary not found on PATH.")
            ),
        )

    def capabilities(self) -> dict:
        return {
            "adapter_id": self.adapter_id,
            "client_version": self.client_version,
            "status": "UNKNOWN",
            "support": {
                "probe": "UNKNOWN",
                "capabilities": "UNKNOWN",
                "ensure_session": "UNSUPPORTED",
                "dispatch": "UNSUPPORTED",
                "watch": "UNSUPPORTED",
                "status": "UNSUPPORTED",
                "cancel": "UNSUPPORTED",
                "transcript": "UNSUPPORTED",
            },
            "error_code": "MODEL_AVAILABILITY_UNKNOWN",
            "error_summary": _UNKNOWN_SUMMARY,
        }

    def ensure_session(self, task: dict) -> dict:
        return self._unsupported("ensure_session", "no verified live session source")

    def dispatch(self, task: dict) -> dict:
        return self._unsupported(
            "dispatch", "live model availability UNKNOWN; no real invocation in this build"
        )

    def watch(self, run_id: str) -> dict:
        return self._unsupported("watch", "no live run supervision in this build")

    def status(self, run_id: str) -> dict:
        return self._unsupported("status", "no run status source in this build")

    def cancel(self, run_id: str) -> dict:
        return self._unsupported("cancel", "no cancellable run in this build")

    def transcript(self, run_id: str) -> dict:
        return self._unsupported("transcript", "no transcript source in this build")
