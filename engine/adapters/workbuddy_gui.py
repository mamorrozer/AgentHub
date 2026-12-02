"""WorkBuddy GUI adapter — MANUAL_REQUIRED.

There is no official programmatic entry point exposed to this build.  We must
NOT fake API success with UI automation.  All operations therefore report
MANUAL_REQUIRED with a human-action note; no UI control is driven.
"""

from .base import AgentAdapter

_MANUAL_SUMMARY = (
    "No official programmatic WorkBuddy GUI entry point is available; "
    "human operation with an explicit target directory and authorization is required."
)


class WorkBuddyGuiAdapter(AgentAdapter):
    adapter_id = "workbuddy-gui"
    client_version = None
    capability_status = "MANUAL_REQUIRED"

    def _manual(self, method):
        return self._result(
            status="MANUAL_REQUIRED",
            error_code="MANUAL_ACTION_REQUIRED",
            error_summary=f"{method}: {_MANUAL_SUMMARY}",
        )

    def probe(self) -> dict:
        return self._manual("probe")

    def capabilities(self) -> dict:
        return {
            "adapter_id": self.adapter_id,
            "client_version": self.client_version,
            "status": "MANUAL_REQUIRED",
            "support": {m: "MANUAL_REQUIRED" for m in (
                "probe", "capabilities", "ensure_session", "dispatch",
                "watch", "status", "cancel", "transcript",
            )},
            "error_code": "MANUAL_ACTION_REQUIRED",
            "error_summary": _MANUAL_SUMMARY,
        }

    def ensure_session(self, task: dict) -> dict:
        return self._manual("ensure_session")

    def dispatch(self, task: dict) -> dict:
        return self._manual("dispatch")

    def watch(self, run_id: str) -> dict:
        return self._manual("watch")

    def status(self, run_id: str) -> dict:
        return self._manual("status")

    def cancel(self, run_id: str) -> dict:
        return self._manual("cancel")

    def transcript(self, run_id: str) -> dict:
        return self._manual("transcript")
