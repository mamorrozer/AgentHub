"""Legacy MCP observations must never represent ownership after process exit."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


class LegacyWorkflowTests(unittest.TestCase):
    def test_restart_and_lost_terminal_write(self):
        script = Path(__file__).with_name("b03_mcp_probe.py")
        result = subprocess.check_output([sys.executable, "-B", script], timeout=60)
        self.assertEqual(json.loads(result), dict(writer_exit=73, fresh="UNCERTAIN",
                                                  memory="UNCERTAIN", restart="UNCERTAIN"))

    def test_list_detail_and_initial_disk_failure(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": tmp}):
            os.environ.pop("AGENTHUB_DATA_DIR", None)
            from agenthub_workers import agenthub_mcp as m
            with patch.object(m, "_ASYNC_TASKS", {}), patch.object(
                    m, "_resolve_data_root_safe", return_value=Path(tmp)):
                for state in ("QUEUED", "RUNNING", "SUCCEEDED"):
                    key = "wf-" + state.lower()
                    self.assertTrue(m._persist_workflow_state(dict(run_id=key, status=state), Path(tmp)))
                    self.assertEqual(m._load_workflow_record(key)["status"], state)
                    m._ASYNC_TASKS.clear()
                    expected = state if state == "SUCCEEDED" else "UNCERTAIN"
                    self.assertEqual(m._load_workflow_record(key)["status"], expected)
                    tasks = m._handle_ah_task_status({})["structuredContent"]["tasks"]
                    self.assertEqual(next(t for t in tasks if t["run_id"] == key)["status"], expected)
                with patch.object(m, "atomic_write_json", side_effect=OSError()):
                    self.assertFalse(m._persist_workflow_state(dict(run_id="wf-bad", status="QUEUED"), Path(tmp)))
                    self.assertEqual(m._load_workflow_record("wf-bad")["reason_code"],
                                     "WORKFLOW_STATE_WRITE_FAILED")
