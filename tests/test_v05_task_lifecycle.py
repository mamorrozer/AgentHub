"""TEST_ONLY: read-only lifecycle projections; never performs human approval."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT, ROOT / "src"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from agenthub_task_center import actions, model
from agenthub_task_center.lifecycle import next_step
from agenthub_integration.model import _approvals
from n02 import cli


def moment(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def task(state="APPROVED", **values):
    return {"task_id": "N02-TEST-ONLY", "state": state,
            "content_sha256": "a" * 64, "approval_digest": "b" * 64,
            "approval_expires_at": moment(3600), "expires_at": moment(7200),
            **values}


def source(ledger=None):
    return SimpleNamespace(approval_entry="agenthub-admin.cmd", approval_config_arg="",
                           ledger=ledger)


class ProjectionTests(unittest.TestCase):
    def test_restored_terminal_task_still_reads_verified_result(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / ".ahmig"
            marker.mkdir()
            (marker / "ROLLBACK_STATE.json").write_text('{"state":"ROLLED_BACK"}')
            result_file = root / "RESULT.md"
            data = b"TEST_ONLY completed result\n"
            result_file.write_bytes(data)
            row = task("SUCCEEDED", result_rel_path="RESULT.md",
                       result_sha256=hashlib.sha256(data).hexdigest())
            local_source = source(root / "n02.db")
            local_source.workspace = root
            local_source.outbox = None
            with patch.object(actions.n02_ledger, "lookup", return_value=row):
                result = actions.result_slice(None, local_source, row["task_id"])
            self.assertTrue(result["verified"])
            self.assertEqual(result["text"], data.decode())
            self.assertEqual(result["state"], "SUCCEEDED")

    def test_valid_managed_epoch_offers_precheck_without_authorizing_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "n02.db"
            connection = sqlite3.connect(db)
            connection.execute("create table tasks (task_id text)")
            connection.commit()
            connection.close()
            tool = ROOT / "tools" / "af05_migration"
            if str(tool) not in sys.path:
                sys.path.insert(0, str(tool))
            from ahmig import authorize
            authorize.write_marker(root, {"root": str(root), "n02": {"task_ledger": {}}},
                                   migration_id="TEST_ONLY")
            # The marker's target epoch is migration-owned, not hard-coded here.
            marker = json.loads((root / ".ahmig" / "authorization_epoch.json").read_text())
            (root / ".ahmig" / "data_epoch.json").write_text(json.dumps({"epoch": marker["data_epoch"]}))
            card = model._approval_block(source(db), task(approved_at=moment(0)))
            self.assertTrue(card["availability"]["ok"], card)
            self.assertEqual(card["availability"]["code"], "TIME_AND_EPOCH_VALID")
            self.assertFalse(card["availability"]["execution_authorized"])
            self.assertIn("task-run", card["command"])

    def test_expired_approval_does_not_offer_task_run(self):
        card = model._approval_block(source(), task(approval_expires_at=moment(-60)))
        self.assertNotIn("task-run", card["command"])
        self.assertEqual(card["availability"]["code"], "APPROVAL_EXPIRED")
        self.assertFalse(card["availability"]["ok"])
        self.assertEqual(card["state"], "APPROVED")  # never rewrites ledger state

    def test_expired_draft_does_not_offer_approval_or_phrase(self):
        card = model._approval_block(source(), task("RECEIVED", expires_at=moment(-60)))
        self.assertEqual(card["command"], "")
        self.assertEqual(card["phrase"], "")
        self.assertEqual(card["availability"]["code"], "DRAFT_EXPIRED")

    def test_unreadable_expiry_fails_closed(self):
        card = model._approval_block(source(), task(approval_expires_at="broken"))
        self.assertNotIn("task-run", card["command"])
        self.assertFalse(card["availability"]["ok"])

    def test_missing_approval_binding_does_not_offer_execution(self):
        card = model._approval_block(source(), task(approval_digest=""))
        self.assertNotIn("task-run", card["command"])
        self.assertEqual(card["availability"]["code"], "APPROVAL_UNBOUND")

    def test_malformed_epoch_does_not_break_read_only_projection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "n02.db"
            connection = sqlite3.connect(db)
            connection.execute("create table tasks (task_id text)")
            connection.commit()
            connection.close()
            marker = root / ".ahmig"
            marker.mkdir()
            (marker / "authorization_epoch.json").write_text(json.dumps({
                "schema": "agenthub.af05.authorization_epoch/1",
                "policy": "LEGACY_APPROVALS_NOT_VALID_FOR_EXECUTION",
                "migrated_at": moment(-60), "data_epoch": [],
            }))
            (marker / "data_epoch.json").write_text('{"epoch":1}')
            card = model._approval_block(source(db), task())
            self.assertFalse(card["availability"]["ok"])
            self.assertNotIn("task-run", card["command"])

    def test_rolled_back_epoch_hides_run_without_mutating_ledger(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "n02" / "var" / "n02.db"
            db.parent.mkdir(parents=True)
            connection = sqlite3.connect(db)
            connection.execute("create table tasks (task_id text)")
            connection.commit()
            connection.close()
            marker = root / ".ahmig"
            marker.mkdir()
            (marker / "ROLLBACK_STATE.json").write_text('{"state":"ROLLED_BACK"}')
            before = {p.relative_to(root).as_posix(): p.read_bytes()
                      for p in root.rglob("*") if p.is_file()}
            card = model._approval_block(source(db), task())
            self.assertNotIn("task-run", card["command"])
            self.assertEqual(card["availability"]["code"], "AUTHORIZATION_EPOCH_ROLLED_BACK")
            after = {p.relative_to(root).as_posix(): p.read_bytes()
                     for p in root.rglob("*") if p.is_file()}
            self.assertEqual(after, before)

    def test_unknown_epoch_does_not_claim_approved_task_executable(self):
        card = model._approval_block(source(), task())
        self.assertNotIn("task-run", card["command"])
        self.assertFalse(card["availability"]["ok"])

    def test_home_console_does_not_reconstruct_a_blocked_run_command(self):
        row = task(approval_expires_at=moment(-60))
        row["approval"] = model._approval_block(source(), row)
        projected = _approvals([row])[0]
        self.assertEqual(projected["command"], "")
        self.assertEqual(projected["confirm_phrase"], "")
        self.assertEqual(projected["availability"]["code"], "APPROVAL_EXPIRED")

    def test_home_console_does_not_reconstruct_expired_draft_approval(self):
        row = task("RECEIVED", expires_at=moment(-60))
        row["approval"] = model._approval_block(source(), row)
        projected = _approvals([row])[0]
        self.assertEqual(projected["command"], "")
        self.assertEqual(projected["confirm_phrase"], "")

    def test_terminal_card_does_not_ask_for_empty_approval_phrase(self):
        with patch.object(actions.n02_ledger, "lookup", return_value=task("SUCCEEDED")):
            card = actions.approval_card(None, source(), "N02-TEST-ONLY")
        self.assertNotIn('输入 ""', card["warning"])
        self.assertIn("终态", card["warning"])


class StatusTests(unittest.TestCase):
    def test_approval_preview_names_the_exact_data_root_before_confirmation(self):
        row = task(project_id="synthetic-project", project_identity="synthetic",
                   goal="TEST_ONLY", constraints=[], allowed_files=[], expected_artifacts=[],
                   required_capabilities=[], preferred_worker="local", budget={}, file_sha256="c" * 64)
        preview = {"expires_at": moment(3600), "approved_by": "TEST_ONLY",
                   "controller_contract": "TEST_ONLY", "approval_digest": "b" * 64,
                   "confirmation_phrase": "TEST_ONLY"}
        cfg = SimpleNamespace(data_root=Path("synthetic-data"), ledger=Path("synthetic.db"),
                              submitter="TEST_ONLY")
        displayed = "\n".join(cli._approval_display(row, preview, cfg))
        self.assertIn(str(cfg.data_root.resolve()), displayed)
        self.assertIn(str(cfg.ledger.resolve()), displayed)

    def test_approval_receipt_survives_concurrent_execution_start(self):
        persisted = task("RUNNING")
        self.assertEqual(cli._confirmed_approval(persisted, "b" * 64), persisted)

    def test_approval_receipt_refuses_digest_mismatch(self):
        with self.assertRaises(cli.StoreError):
            cli._confirmed_approval(task(), "wrong-digest")

    def test_legal_backend_status_does_not_claim_it_is_unknown(self):
        self.assertNotIn("暂不能", next_step("APPROVED_AND_STABLE"))
        self.assertIn("重新验证", next_step("APPROVED_AND_STABLE"))

    def test_already_executed_status_explains_no_replay(self):
        self.assertIn("不重放", next_step("ALREADY_EXECUTED"))

    def test_status_reports_exact_root_and_recovery_guidance(self):
        store = Mock()
        store.task.return_value = task()
        store.events.return_value = []
        cfg = SimpleNamespace(data_root=Path("synthetic-data"), ledger=Path("synthetic.db"))
        output = io.StringIO()
        check = {"ok": False, "code": "AUTHORIZATION_EPOCH_ROLLED_BACK", "detail": "restored"}
        with patch.object(cli, "open_store", return_value=store), \
                patch.object(cli.approval, "check_executable", return_value=check), \
                contextlib.redirect_stdout(output):
            cli.cmd_status(SimpleNamespace(task_id="N02-TEST-ONLY", json=True), cfg)
        result = json.loads(output.getvalue())
        self.assertEqual(result.get("context", {}).get("data_root"), str(cfg.data_root.resolve()))
        self.assertEqual(result.get("context", {}).get("ledger"), str(cfg.ledger.resolve()))
        self.assertIn("恢复", result["next_step"])
        self.assertEqual(result["executable"], check)


if __name__ == "__main__":
    unittest.main()
