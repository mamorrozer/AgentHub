# -*- coding: utf-8 -*-
"""Task approval cards must preserve task identity and expiry semantics."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agenthub_integration.model import _approvals  # noqa: E402
from agenthub_task_center.model import build_ledger_task  # noqa: E402


def _task(state: str, approval_state: str, approval_expires_at: str = "") -> dict:
    return {
        "task_id": "N02-TC-20261208-TEST01",
        "project_id": "synthetic-project",
        "project_name": "Synthetic Project",
        "state": state,
        "mode": "L0",
        "template": "L0_deterministic",
        "constraints": [],
        "budget": {"max_runtime_seconds": 30, "max_launches": 0},
        "received_at": "2026-12-08T08:00:00Z",
        "expires_at": "2026-12-08T12:00:00Z",
        "approval": {
            "state": approval_state,
            "expires_at": approval_expires_at,
            "phrase": "APPROVE N02-TC-20261208-TEST01 abcdef1234",
            "command": "agenthub-admin.cmd task-approve N02-TC-20261208-TEST01",
            "digest": "sha256:task-digest",
        },
    }


class TaskApprovalProjectionTests(unittest.TestCase):
    def test_ledger_task_keeps_draft_expiry_in_ui_approval_projection(self) -> None:
        row = _task("RECEIVED", "RECEIVED")
        source = SimpleNamespace(
            id="synthetic-source",
            label="Synthetic source",
            approval_entry="agenthub-admin.cmd",
            approval_config_arg="",
            projects={"synthetic-project": Path("Synthetic Project")},
            outbox=None,
            workspace=None,
            engineering_root=None,
            inbox=None,
        )
        projected = build_ledger_task(
            source,
            row,
            n04=None,
            outbox=None,
            panel_doc={},
            runtime={},
            table={"l0_plan": []},
            plans={},
        )

        self.assertEqual(projected["expires_at"], "2026-12-08T12:00:00Z")
        self.assertEqual(_approvals([projected])[0]["expires_at"],
                         "2026-12-08T12:00:00Z")

    def test_pending_task_approval_is_not_projected_as_a_budget_request(self) -> None:
        row = _approvals([_task("RECEIVED", "RECEIVED")])[0]

        self.assertEqual(row["kind"], "task")
        self.assertEqual(row["task_id"], "N02-TC-20261208-TEST01")
        self.assertEqual(row["expires_at"], "2026-12-08T12:00:00Z")
        self.assertEqual(row["approval_expires_at"], "")
        self.assertTrue(row["command"].startswith("agenthub-admin.cmd task-approve"))
        self.assertTrue(row["confirm_phrase"].startswith("APPROVE "))
        self.assertNotIn("client", row)
        self.assertNotIn("amount", row)

    def test_approved_task_keeps_draft_and_approval_expiry_separate(self) -> None:
        row = _approvals([
            _task("APPROVED", "APPROVED", "2026-12-08T10:30:00Z")
        ])[0]

        self.assertEqual(row["state"], "APPROVED")
        self.assertEqual(row["expires_at"], "2026-12-08T12:00:00Z")
        self.assertEqual(row["approval_expires_at"], "2026-12-08T10:30:00Z")
        self.assertTrue(row["command"].endswith(
            "task-approve N02-TC-20261208-TEST01"))
