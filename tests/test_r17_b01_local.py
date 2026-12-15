"""Isolated L0 execution through the real N02, Controller and Engine."""
import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from src.n02 import approval, config, controller, epoch_gate, intake, protocol, store
from agenthub_orchestration import OrchestrationRouter, SharedControlPlane
from agenthub_orchestration.local import N02LocalExecutor

ROOT = Path(__file__).resolve().parents[1]
TASK = "N02-B01-LOCAL"


class LocalTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ))
        for name in ("AGENTHUB_DATA_DIR", "AGENTHUB_TEST_DATA_ROOT", "AGENTHUB_DATA_ROOT_MODE"):
            os.environ.pop(name, None)
        (root / "data_root.meta.json").write_text(json.dumps({
            "schema": "agenthub.data-root/1", "product": "AgentHub",
            "data_root_id": "b01-synthetic", "version": "0.4.1-preview",
            "build_id": "v041-b01-unit"}))
        with patch.object(sys, "path", [str(ROOT / "tools" / "af05_migration"), *sys.path]):
            from ahmig import upgrade
            migrated = upgrade({"mode": "apply", "data_root": str(root), "app_root": str(ROOT)})
        self.assertTrue(migrated["ok"], migrated)
        os.environ["AGENTHUB_DATA_DIR"] = str(root)
        project = root / "project"
        (project / "files").mkdir(parents=True)
        (project / "project.json").write_text(json.dumps({
            "schema": "agenthub.n02.project/1", "project_id": "b01-local"}))
        (project / "files/requirements.md").write_text(
            "REQ-01: Check arithmetic.\nREQ-02: Verify hashes.\n"
            "REQ-03: Check output.\n[AMBIGUITY] REQ-03: Which output?\n")
        with patch.object(config, "data_root", return_value=root):
            self.config = config.Config({
                "schema": config.SCHEMA, "python": sys.executable,
                "projects": {"b01-local": {"root": str(project)}}})
        self.store = store.open_store(self.config.ledger)
        self.addCleanup(self.store.close)
        self.executor = OrchestrationRouter(SharedControlPlane(executor=N02LocalExecutor(self.config, self.store)))
        self.expiry = protocol.iso(protocol.now_utc() + timedelta(hours=1))
        draft = {"task_id": TASK, "project_id": "b01-local", "goal": "Check arithmetic",
                 "constraints": [], "allowed_files": ["requirements.md"],
                 "expected_artifacts": ["requirements.json", "synthetic_check.json"], "preferred_worker": "local",
                 "required_capabilities": ["deterministic"], "expires_at": self.expiry,
                 "idempotency_key": "synthetic-b01",
                 "budget": {"max_model_launches": 0, "max_runtime_seconds": 60}}
        (self.config.inbox / "task.json").write_text(json.dumps(draft))
        scan = intake.scan(self.config, self.store)
        self.assertTrue(scan["created"], scan)

    def tearDown(self):
        from personal import quota
        root = controller.workspace_for(self.config, self.store.task(TASK))
        entry = quota._GATEWAYS.pop(str(root.resolve()), None)
        if entry:
            state = entry["gateway"].state
            for key, value in list(quota._RESERVATION_STATE.items()):
                if value is state:
                    quota._RESERVATION_STATE.pop(key)
            state.close()

    def approve_fixture(self):
        binding = approval.binding(
            self.store.task(TASK), approved_by="synthetic", expires_at=self.expiry,
            client=self.config.submitter, epoch=epoch_gate.binding_fields(self.config, conn=self.store.db))
        self.store.approve(TASK, approved_by="synthetic", digest=approval.digest_of(binding),
                           expires_at=self.expiry, console="synthetic fixture")

    def test_real_l0_and_cross_layer_replay(self):
        self.approve_fixture()
        with patch.object(controller, "authorize", wraps=controller.authorize) as authorize:
            result = self.executor.execute(TASK, caller_id="claude")
            self.assertEqual(result["status"], "RESULT_READY", result)
            self.assertGreater(len(result["evidence"]), 1)
            self.assertEqual(result["identity"]["attempt_id"], self.store.task(TASK)["current_attempt_id"])
            replay = self.executor.execute(TASK, caller_id="agy", layer="LIGHTWEIGHT_INVOKE")
            self.assertEqual(replay["reason_code"], "NO_SAFE_REPLAY")
            authorize.assert_called_once()

    def test_lightweight_cannot_bypass_approval_or_uncertainty(self):
        def invoke():
            return self.executor.execute(TASK, caller_id="agy", layer="LIGHTWEIGHT_INVOKE")
        self.assertEqual(invoke()["status"], "BLOCKED")
        self.approve_fixture()
        with patch.object(controller, "run_controller", side_effect=controller.ControllerError(
                "CONTROLLER_TIMEOUT", "synthetic timeout")) as run:
            self.assertEqual(invoke()["status"], "UNCERTAIN")
            self.assertEqual(invoke()["reason_code"], "UNCERTAIN_REPLAY_FORBIDDEN")
            run.assert_called_once()

    def test_missing_epoch_and_mismatched_ledger(self):
        self.approve_fixture()
        with patch.object(epoch_gate, "status", return_value={"ok": True, "epoch": None}), \
                patch.object(controller, "execute") as run:
            result = self.executor.execute(TASK, caller_id="codex", layer="LIGHTWEIGHT_INVOKE")
            self.assertEqual(result["reason_code"], "APPROVAL_EPOCH_REQUIRED")
            run.assert_not_called()
        with self.assertRaisesRegex(ValueError, "N02_LEDGER_MISMATCH"):
            from types import SimpleNamespace
            N02LocalExecutor(self.config, SimpleNamespace(db_path=self.config.ledger.with_suffix(".other")))

    def test_unknown_id_is_refused_before_controller(self):
        from agenthub_orchestration import ContractValidationError
        with patch.object(controller, "execute") as run, self.assertRaisesRegex(
                ContractValidationError, "PERMISSION_DENIED"):
            self.executor.execute("other-task", caller_id="codex")
        run.assert_not_called()
