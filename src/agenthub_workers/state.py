"""Attempt-scoped state document and append-only event log."""

from __future__ import annotations

from pathlib import Path

from .ids import identity
from .storage import atomic_write_json, append_jsonl, path_lock, read_json, utc_now


class WorkerState:
    def __init__(self, run_root, task):
        self.run_root = Path(run_root)
        self.task = task
        self.path = self.run_root / "state.json"
        self.event_path = self.run_root / "events.jsonl"
        self.identity = identity(task)

    def create(self, adapter_id, *, status="NEW", reason_code="OK", budget=None):
        with path_lock(self.path):
            existing = read_json(self.path)
            if existing is not None:
                return existing
            document = {
                "schema": "agenthub.worker-state/1",
                "adapter_id": adapter_id,
                "client_id": self.task["client_id"],
                "identity": self.identity,
                "status": status,
                "reason_code": reason_code,
                "reason_detail": None,
                "session_id": None,
                "created_at": utc_now(),
                "updated_at": utc_now(),
                "terminal_at": None,
                "budget": budget or {},
                "request": None,
                "prepared": None,
                "launch": None,
                "start_outcome": None,
                "stdout_path": None,
                "stderr_path": None,
                "client_report": None,
                "artifacts": None,
                "reconcile_receipts": {},
                "cleanup": None,
                "replay_allowed": False,
                "next_attempt_required": False,
                "test_only": True,
                "production_eligible": False,
            }
            atomic_write_json(self.path, document)
            self._event_unlocked("STATE_CREATED", {"status": status, "reason_code": reason_code})
            return document

    def get(self):
        document = read_json(self.path)
        if document is None:
            raise FileNotFoundError("worker state does not exist")
        return document

    def update(self, **changes):
        with path_lock(self.path):
            document = self.get()
            document.update(changes)
            document["updated_at"] = utc_now()
            if document["status"] in {
                "RESULT_READY", "FAILED", "REJECTED", "CANCELLED", "TIMEOUT",
                "UNCERTAIN", "BLOCKED", "MANUAL_REQUIRED", "CLEANED",
            } and document.get("terminal_at") is None:
                document["terminal_at"] = document["updated_at"]
            atomic_write_json(self.path, document)
            return document

    def transition(self, status, reason_code, *, detail=None, **changes):
        with path_lock(self.path):
            document = self.get()
            previous = document["status"]
            document.update(changes)
            document["status"] = status
            document["reason_code"] = reason_code
            document["reason_detail"] = detail
            document["updated_at"] = utc_now()
            if status in {
                "RESULT_READY", "FAILED", "REJECTED", "CANCELLED", "TIMEOUT",
                "UNCERTAIN", "BLOCKED", "MANUAL_REQUIRED", "CLEANED",
            } and document.get("terminal_at") is None:
                document["terminal_at"] = document["updated_at"]
            atomic_write_json(self.path, document)
            self._event_unlocked("STATE_TRANSITION", {
                "from": previous, "to": status, "reason_code": reason_code,
            })
            return document

    def event(self, event_type, values=None):
        with path_lock(self.path):
            return self._event_unlocked(event_type, values or {})

    def _event_unlocked(self, event_type, values):
        sequence = 0
        if self.event_path.is_file():
            try:
                with self.event_path.open("r", encoding="utf-8") as stream:
                    sequence = sum(1 for _ in stream)
            except OSError:
                sequence = 0
        append_jsonl(self.event_path, {
            "schema": "agenthub.worker-event/1",
            "seq": sequence + 1,
            "at": utc_now(),
            "event": event_type,
            "run_id": self.task["run_id"],
            "attempt_id": self.task["attempt_id"],
            "values": values,
        })
        return sequence + 1

    def add_reconcile_receipt(self, evidence_sha256, receipt):
        with path_lock(self.path):
            document = self.get()
            receipts = document.setdefault("reconcile_receipts", {})
            if evidence_sha256 in receipts:
                return False, receipts[evidence_sha256]
            receipts[evidence_sha256] = receipt
            document["updated_at"] = utc_now()
            atomic_write_json(self.path, document)
            self._event_unlocked("RECONCILE_RECEIPT", {
                "evidence_sha256": evidence_sha256, "decision": receipt.get("decision"),
            })
            return True, receipt
