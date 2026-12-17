"""Each request uses a fresh Controller process and a disposable B01 ledger."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import test_r17_b01_local as fixture

TASK = fixture.TASK


class ControllerJobRPC(unittest.TestCase):
    approve_fixture = fixture.LocalTests.approve_fixture
    tearDown = fixture.LocalTests.tearDown

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # An installed copy carries config/data_root.json from the wizard.  A
        # child process given only AGENTHUB_DATA_DIR would then see two
        # conflicting declarations and correctly refuse to start.  Run the
        # controller against one read-only application copy without that
        # machine-specific config; each case still gets its own data root and
        # the production-mode data-root guard stays fully enabled.
        app_tmp = tempfile.mkdtemp(prefix="b03-app-")
        cls.addClassCleanup(shutil.rmtree, app_tmp, True)
        cls.app_root = Path(app_tmp)
        shutil.copytree(
            fixture.ROOT, cls.app_root, dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(
                "__pycache__", "*.pyc", ".venv", "runtime", "tests",
                "data_root.json"))

    def setUp(self):
        fixture.LocalTests.setUp(self)
        config = self.config.data_root / "rpc-config.json"
        config.write_text(json.dumps(self.config.raw), encoding="utf-8")
        self.env = dict(os.environ, AGENTHUB_N02_CONFIG=str(config),
                        AGENTHUB_JOB_CALLER="b03-test", AGENTHUB_JOB_MODE="local",
                        AGENTHUB_MCP_PROFILE="all", PYTHONUTF8="1",
                        PYTHONPATH=str(self.app_root))

    def rpc(self, operation, **extra):
        tool = "agenthub_job_" + operation
        args = {"task_id" if operation == "submit" else "job_id": TASK, **extra}
        requests = [
            {"id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "b03-test", "version": "1"}}},
            {"method": "notifications/initialized"},
            {"id": 2, "method": "tools/list"},
            {"id": 3, "method": "tools/call", "params": {"name": tool, "arguments": args}},
            {"id": 4, "method": "shutdown"},
        ]
        wire = "".join(json.dumps({"jsonrpc": "2.0", **req}) + "\n" for req in requests)
        proc = subprocess.run(
            [sys.executable, "-m", "personal.controller.mcp_server"],
            cwd=self.app_root, env=self.env, input=wire, capture_output=True,
            encoding="utf-8", timeout=100)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        replies = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4], proc.stderr)
        for reply in replies:
            self.assertEqual(reply["jsonrpc"], "2.0")
            self.assertNotIn("error", reply)
        self.assertIn("serverInfo", replies[0]["result"])
        names = {entry["name"] for entry in replies[1]["result"]["tools"]}
        if self.env["AGENTHUB_MCP_PROFILE"] == "readonly":
            self.assertNotIn("agenthub_job_submit", names)
            self.assertNotIn("agenthub_job_cancel", names)
            self.assertNotIn("agenthub_job_reconcile", names)
        else:
            for op in ("submit", "status", "collect", "verify", "cancel", "reconcile"):
                self.assertIn("agenthub_job_" + op, names)
        return replies[2]["result"]["structuredContent"]

    def test_reopen_collect_verify_and_detect_tampering(self):
        self.approve_fixture()
        submitted = self.rpc("submit")
        self.assertTrue(submitted["ok"], submitted)
        self.assertEqual(submitted["job_id"], TASK)
        attempt = self.store.task(TASK)["current_attempt_id"]
        self.assertTrue(attempt)
        self.assertFalse(self.rpc("submit")["ok"])
        self.assertEqual(self.store.task(TASK)["current_attempt_id"], attempt)
        self.assertEqual(self.rpc("status")["state"], "SUCCEEDED")
        for op in ("collect", "verify"):
            result = self.rpc(op)
            self.assertTrue(result["verified"], result)
        artifact = self.config.outbox / TASK / self.store.artifacts(TASK)[0]["rel_path"]
        self.assertTrue(artifact.is_file())
        artifact.write_bytes(b"modified after collection")
        for op in ("verify", "collect"):
            result = self.rpc(op)
            self.assertFalse(result["ok"], result)
            self.assertFalse(result.get("verified"), result)

    def test_cancel_bound_to_host_identity(self):
        self.env["AGENTHUB_JOB_MODE"] = "queued"
        self.approve_fixture()
        submitted = self.rpc("submit")
        self.assertTrue(submitted["ok"], submitted)
        self.env["AGENTHUB_JOB_CALLER"] = "another-host"
        self.assertFalse(self.rpc("status")["ok"])
        self.assertFalse(self.rpc("cancel", caller_id="b03-test")["ok"])
        self.assertFalse(self.rpc("cancel")["ok"])
        self.env["AGENTHUB_JOB_CALLER"] = "b03-test"
        self.assertTrue(self.rpc("cancel")["ok"])
        self.assertEqual(self.rpc("status")["state"], "CANCELLED")
        self.assertFalse(self.rpc("submit")["ok"])
        self.assertFalse(self.store.task(TASK).get("execution_started_at"))

    def test_unapproved_and_readonly_cannot_launch(self):
        self.assertFalse(self.rpc("submit")["ok"])
        self.approve_fixture()
        self.env["AGENTHUB_MCP_PROFILE"] = "readonly"
        self.assertEqual(self.rpc("submit")["error"]["code"], "READ_ONLY_PROFILE")
        self.assertEqual(self.store.task(TASK)["state"], "APPROVED")

    def test_uncertain_reconciliation_over_stdio(self):
        from unittest.mock import patch
        from agenthub_orchestration.jobs import Runtime
        from n02 import controller

        self.approve_fixture()
        runtime = Runtime(self.config, self.store, self.env["AGENTHUB_JOB_CALLER"])
        self.assertTrue(runtime.submit(TASK)["ok"])
        with patch.object(controller, "run_controller",
                          side_effect=controller.ControllerError("CONTROLLER_TIMEOUT", "fixture")):
            self.assertEqual(runtime.run_once(TASK)["state"], "UNCERTAIN")
        result = self.rpc("reconcile")
        self.assertEqual(result["state"], "UNCERTAIN", result)
        self.assertEqual(result["reconciliation"]["resolution"], "HELD")
        self.assertFalse(self.rpc("submit")["ok"])
