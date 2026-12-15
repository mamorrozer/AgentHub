"""Diagnostic, not a passing acceptance test. Run from the checkout root."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch


def probe(root, mode):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from agenthub_workers import agenthub_mcp as mcp

    key = "wf-b03-fixture"
    record = {"run_id": key, "status": "RUNNING", "updated_at": "2000-01-01T00:00:00Z"}
    with patch.object(mcp, "_resolve_data_root_safe", return_value=Path(root)):
        if mode == "write":
            mcp._persist_workflow_state(record, Path(root))
            os._exit(73)
        if mode == "disk_error":
            with patch.object(mcp, "atomic_write_json", side_effect=OSError("fixture")):
                mcp._persist_workflow_state(dict(record, status="FAILED"), Path(root))
        print(mcp._handle_ah_task_status({"run_id": key})["structuredContent"]["status"])


if __name__ == "__main__":
    if len(sys.argv) == 1:
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, AGENTHUB_DATA_ROOT_MODE="test", AGENTHUB_TEST_DATA_ROOT=tmp)
            env.pop("AGENTHUB_DATA_DIR", None)
            cmd = [sys.executable, "-B", __file__]
            result = {"writer_exit": subprocess.call(cmd + ["write"], env=env, timeout=15)}
            for label, action in [("fresh", "read"), ("memory", "disk_error"), ("restart", "read")]:
                result[label] = subprocess.check_output(
                    cmd + [action], env=env, text=True, timeout=15).strip()
            print(json.dumps(result))
    elif os.environ.get("AGENTHUB_DATA_ROOT_MODE") == "test":
        probe(os.environ["AGENTHUB_TEST_DATA_ROOT"], sys.argv[1])
