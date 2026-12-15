"""WorkBuddy ACP adapter: deliberately BLOCKED until a real initialize exists.

The ACP codec and fixture validate our own framing only.  Historical config,
CLI help, wb-shim, OAuth files and a synthetic handshake are explicitly not
evidence of a real WorkBuddy ACP initialize.  No process or GUI is started here.
"""

from __future__ import annotations

from ..base import BaseWorkerAdapter
from ..ids import IdentityError, validate_task


class WorkBuddyAcpAdapter(BaseWorkerAdapter):
    adapter_id = "workbuddy-acp-adapter"
    client_id = "workbuddy-acp"
    client_kind = "stdio-jsonrpc-unverified"
    auto_dispatch_candidate = False
    supported = False

    def doctor(self):
        return self._base_envelope(
            "doctor", None, "BLOCKED", "ACP_INITIALIZE_UNPROVEN",
            reason_detail=("No real WorkBuddy ACP initialize response has been recorded. "
                           "Config files, CLI help and synthetic JSON-RPC frames are not a handshake."),
            data={
                "capabilities": self.capabilities(),
                "checks": {
                    "acp_initialize": "NOT_VERIFIED_REAL",
                    "stdio_framing": "VERIFIED_SYNTHETIC_ONLY",
                    "mcp_tools": "NOT_VERIFIED",
                    "session_management": "NOT_VERIFIED",
                    "cancel": "NOT_VERIFIED",
                },
                "real_client_status": "NOT_RUN",
                "model_request": "NONE",
                "gui_action": "NONE",
            },
        )

    def prepare(self, task):
        try:
            validate_task(task)
        except (IdentityError, ValueError) as exc:
            return self._base_envelope("prepare", task, "REJECTED", "INPUT_INVALID",
                                       reason_detail=str(exc))
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            state.create(self.adapter_id)
            state.transition("BLOCKED", "ACP_INITIALIZE_UNPROVEN",
                             detail="prepare is fail-closed for WorkBuddy ACP")
            return self._envelope_for_state("prepare", state)
        return self._envelope_for_state("prepare", document)

    def start(self, task):
        return self._blocked(task, "start")

    def poll(self, task):
        return self._blocked(task, "poll")

    def cancel(self, task):
        return self._blocked(task, "cancel")

    def reconcile(self, task, **kwargs):
        return self._blocked(task, "reconcile")

    def collect_artifacts(self, task):
        return self._blocked(task, "collect_artifacts")

    def _blocked(self, task, operation):
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope(operation, task, "BLOCKED",
                                       "ACP_INITIALIZE_UNPROVEN",
                                       reason_detail="no verified ACP session exists",
                                       data={"start_outcome": "NOT_STARTED"})
        return self._envelope_for_state(operation, document, status="BLOCKED",
                                        reason_code="ACP_INITIALIZE_UNPROVEN",
                                        data={"start_outcome": "NOT_STARTED"})

    def cleanup(self, task):
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("cleanup", task, "BLOCKED",
                                       "PROCESS_NOT_STARTED",
                                       reason_detail="no prepared attempt")
        if document["status"] == "CLEANED":
            return self._envelope_for_state("cleanup", document,
                                            reason_code="IDEMPOTENT_REPLAY",
                                            data={"idempotent": True})
        previous = document["status"]
        state.transition("CLEANED", "CLEANED", previous_status=previous,
                         cleanup={"evidence_retained": True, "process_started": False})
        return self._envelope_for_state("cleanup", state)

    def capabilities(self):
        return {
            "operation_contract": [
                "doctor", "prepare", "start", "poll", "cancel", "reconcile",
                "collect_artifacts", "cleanup",
            ],
            "client_family": "WorkBuddy ACP",
            "transport": "stdio-jsonrpc-unverified",
            "auto_dispatch_candidate": False,
            "test_only_verified": True,
            "real_client_status": "NOT_RUN",
            "supports": {
                "doctor": True, "prepare": False, "start": False, "poll": False,
                "cancel": False, "reconcile": False, "collect_artifacts": False,
                "cleanup": True,
            },
            "blocker": "ACP_INITIALIZE_UNPROVEN",
            "synthetic_codec_tests": "local fixture only",
        }
