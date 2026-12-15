"""Manual WorkBuddy route and other no-CLI fallback clients.

A human operator must produce a signed-off local receipt before any output is
considered present.  A manual receipt is not a WorkBuddy ACP/API success and
does not make the adapter an automatic dispatch candidate.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..base import BaseWorkerAdapter
from ..ids import IdentityError, identity, validate_task
from ..manifest import (
    ManifestError, collect_artifacts, normalize_expected_artifacts,
    stage_inputs, write_artifact_manifest,
)
from ..storage import atomic_write_json, read_json, utc_now


class WorkBuddyManualAdapter(BaseWorkerAdapter):
    adapter_id = "workbuddy-manual-adapter"
    client_id = "workbuddy-manual"
    client_kind = "manual-handoff"
    auto_dispatch_candidate = False
    supported = True

    def doctor(self):
        return self._base_envelope(
            "doctor", None, "MANUAL_REQUIRED", "MANUAL_ONLY",
            reason_detail=("WorkBuddy has no verified terminal session contract. "
                           "Use an explicit human handoff; no process, GUI or API request is made."),
            data={"capabilities": self.capabilities(), "real_client_status": "NOT_RUN"},
        )

    def _handoff(self, task):
        return self._run_root(task) / "handoff"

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
            document = None
        if document is not None:
            return self._envelope_for_state("prepare", document,
                                            reason_code="IDEMPOTENT_REPLAY",
                                            data={"idempotent": True})
        state.create(self.adapter_id)
        try:
            expected = normalize_expected_artifacts(task["expected_artifacts"])
            staged = stage_inputs(self._run_root(task), task["inputs"])
        except ManifestError as exc:
            state.transition("REJECTED", "INPUT_INVALID", detail=str(exc))
            return self._envelope_for_state("prepare", state)
        handoff = self._handoff(task)
        handoff.mkdir(parents=True, exist_ok=True)
        request = {
            "schema": "agenthub.manual-handoff/1",
            "identity": identity(task),
            "prompt": task["prompt"],
            "inputs": staged,
            "expected_artifacts": expected,
            "operator_actions": [
                "place artifacts under outputs/",
                "write handoff/RECEIPT.json with operator, action=reviewed|cancelled and note",
                "do not report SUCCESS without files",
            ],
            "created_at": utc_now(),
            "test_only": True,
        }
        atomic_write_json(handoff / "REQUEST.json", request)
        atomic_write_json(self._run_root(task) / "request.json", request)
        budget = {
            "unit": "manual_handoffs", "max_handoffs": 1, "reserved": 0,
            "consumed": 0, "released": 0, "available": 1,
            "records": {}, "test_only": True,
        }
        state.update(request=request, budget=budget)
        state.transition("PREPARED", "OK", prepared={
            "mode": "manual", "handoff_dir": str(handoff), "host_authorized": False,
        })
        return self._envelope_for_state("prepare", state)

    def start(self, task):
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("start", task, "BLOCKED", "PROCESS_NOT_STARTED",
                                       reason_detail="prepare must be called first",
                                       data={"start_outcome": "NOT_STARTED"})
        if document["status"] == "PREPARED":
            state.transition("MANUAL_REQUIRED", "MANUAL_ONLY",
                             detail="no automatic WorkBuddy start; operator handoff required",
                             replay_allowed=False, next_attempt_required=True,
                             start_outcome="NOT_STARTED")
            return self._envelope_for_state("start", state)
        return self._envelope_for_state("start", document)

    def _receipt(self, task):
        path = self._handoff(task) / "RECEIPT.json"
        document = read_json(path)
        if document is None:
            return None, "MANUAL_RECEIPT_REQUIRED"
        if document.get("schema") != "agenthub.manual-receipt/1":
            return None, "INPUT_INVALID"
        if not document.get("operator") or document.get("action") not in {"reviewed", "cancelled"}:
            return None, "INPUT_INVALID"
        return document, "OK"

    def poll(self, task):
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("poll", task, "BLOCKED", "PROCESS_NOT_STARTED")
        receipt, code = self._receipt(task)
        if receipt is None:
            return self._envelope_for_state("poll", document, status="MANUAL_REQUIRED",
                                            reason_code=code)
        if receipt["action"] == "cancelled":
            state.transition("CANCELLED", "MANUAL_ONLY",
                             detail=receipt.get("note"), replay_allowed=False,
                             next_attempt_required=True,
                             manual_receipt=receipt)
            return self._envelope_for_state("poll", state)
        return self._verify_manual(task, state, document, receipt)

    def collect_artifacts(self, task):
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("collect_artifacts", task, "BLOCKED",
                                       "PROCESS_NOT_STARTED")
        receipt, code = self._receipt(task)
        if receipt is None:
            return self._envelope_for_state("collect_artifacts", document,
                                            status="MANUAL_REQUIRED", reason_code=code)
        return self._verify_manual(task, state, document, receipt, operation="collect_artifacts")

    def _verify_manual(self, task, state, document, receipt, operation="poll"):
        result = collect_artifacts(
            self._run_root(task), document["request"]["expected_artifacts"], task)
        manifest = write_artifact_manifest(self._run_root(task), task, result)
        state.update(artifacts=result, artifact_manifest=manifest.name,
                     manual_receipt=receipt)
        if not result["verified"]:
            reason = next((a["reason"] for a in result["artifacts"] if a.get("reason")),
                          "ARTIFACT_MISSING")
            state.transition("REJECTED", reason,
                             detail="manual receipt is not a substitute for files",
                             replay_allowed=False, next_attempt_required=True)
            return self._envelope_for_state(operation, state, status="REJECTED",
                                            reason_code=reason)
        state.transition("RESULT_READY", "OK", replay_allowed=False,
                         next_attempt_required=False,
                         manual_verification="RECEIPT_PLUS_ARTIFACT_HASH",
                         production_eligible=False)
        return self._envelope_for_state(operation, state, status="RESULT_READY",
                                        reason_code="OK",
                                        data={"manual_receipt": True,
                                              "business_acceptance": "NOT_IMPLIED"})

    def cancel(self, task):
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("cancel", task, "BLOCKED", "PROCESS_NOT_STARTED")
        if document["status"] in {"CANCELLED", "CLEANED"}:
            return self._envelope_for_state("cancel", document,
                                            reason_code="IDEMPOTENT_REPLAY",
                                            data={"idempotent": True})
        handoff = self._handoff(task)
        handoff.mkdir(parents=True, exist_ok=True)
        atomic_write_json(handoff / "CANCEL_REQUEST.json", {
            "schema": "agenthub.manual-cancel/1", "at": utc_now(),
            "identity": document["identity"], "requires_operator": True,
        })
        state.transition("MANUAL_REQUIRED", "MANUAL_ONLY",
                         detail="operator must cancel the manual WorkBuddy session",
                         replay_allowed=False, next_attempt_required=True)
        return self._envelope_for_state("cancel", state)

    def reconcile(self, task, *, actor=None, note=None):
        if not actor or not note:
            return self._base_envelope("reconcile", task, "BLOCKED", "INPUT_INVALID",
                                       reason_detail="explicit actor and note are required")
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("reconcile", task, "BLOCKED", "PROCESS_NOT_STARTED")
        receipt, code = self._receipt(task)
        if receipt is None:
            return self._envelope_for_state("reconcile", document,
                                            status="MANUAL_REQUIRED", reason_code=code,
                                            detail="operator receipt is still required")
        return self._verify_manual(task, state, document, receipt, operation="reconcile")

    def cleanup(self, task):
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("cleanup", task, "BLOCKED", "PROCESS_NOT_STARTED")
        if document["status"] == "CLEANED":
            return self._envelope_for_state("cleanup", document,
                                            reason_code="IDEMPOTENT_REPLAY",
                                            data={"idempotent": True})
        if document["status"] == "RUNNING":
            return self._envelope_for_state("cleanup", document, status="BLOCKED",
                                            reason_code="CLEANUP_REFUSED_NOT_TERMINAL")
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
            "client_family": "WorkBuddy manual handoff",
            "transport": "manual",
            "auto_dispatch_candidate": False,
            "test_only_verified": True,
            "real_client_status": "NOT_RUN",
            "supports": {
                "doctor": True, "prepare": True, "start": "MANUAL_REQUIRED",
                "poll": "MANUAL_REQUIRED", "cancel": "MANUAL_REQUIRED",
                "reconcile": "LIMITED_TO_HANDOFF", "collect_artifacts": "LIMITED_TO_HANDOFF",
                "cleanup": True,
            },
            "blocker": "NO_VERIFIED_TERMINAL_SESSION_CONTRACT",
        }


class CodexDisabledAdapter(BaseWorkerAdapter):
    """Codex is intentionally absent from automatic dispatch candidates."""

    adapter_id = "codex-disabled-adapter"
    client_id = "codex"
    client_kind = "disabled"
    auto_dispatch_candidate = False
    supported = False

    def doctor(self):
        return self._base_envelope(
            "doctor", None, "BLOCKED", "CODEX_DISABLED",
            reason_detail="Codex is disabled by TASK 28 and is not a dispatch candidate.",
            data={"capabilities": self.capabilities(), "auto_dispatch_candidate": False},
        )

    def _blocked(self, operation, task):
        return self._base_envelope(operation, task, "BLOCKED", "CODEX_DISABLED",
                                   reason_detail="Codex is disabled")

    def prepare(self, task):
        return self._blocked("prepare", task)

    def start(self, task):
        return self._blocked("start", task)

    def poll(self, task):
        return self._blocked("poll", task)

    def cancel(self, task):
        return self._blocked("cancel", task)

    def reconcile(self, task, **kwargs):
        return self._blocked("reconcile", task)

    def collect_artifacts(self, task):
        return self._blocked("collect_artifacts", task)

    def cleanup(self, task):
        return self._blocked("cleanup", task)

    def capabilities(self):
        return {
            "client_family": "Codex",
            "transport": "disabled",
            "auto_dispatch_candidate": False,
            "test_only_verified": False,
            "real_client_status": "NOT_RUN",
            "blocker": "CODEX_DISABLED",
            "supports": {name: False for name in (
                "doctor", "prepare", "start", "poll", "cancel", "reconcile",
                "collect_artifacts", "cleanup")},
        }
