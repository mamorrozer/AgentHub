"""Regression tests for R17-B07 B01 findings (expected to FAIL before the fix).

Target repo selection:
    R17_B07_REPO=<repo-root> python -B -m unittest \
        audit.r17_b07.tests.test_b01_audit
Defaults to the worktree containing this audit directory.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

def _repo_root(start: Path) -> Path:
    for parent in (start, *start.parents):
        if (parent / "src" / "agenthub_workers").is_dir() or (parent / "agenthub_workers").is_dir():
            return parent
    return start


TARGET = Path(os.environ.get("R17_B07_REPO") or _repo_root(Path(__file__).resolve())).resolve()
for _p in (str(TARGET), str(TARGET / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.environ.setdefault("AGENTHUB_DATA_ROOT_MODE", "test")
os.environ.setdefault("AGENTHUB_TEST_DATA_ROOT",
                      tempfile.mkdtemp(prefix="r17-b07-b01-test-data-"))


class B01AuditRegressions(unittest.TestCase):
    def test_lightweight_owner_requires_non_empty_epoch(self):
        from agenthub_orchestration import (ContractValidationError, HostAttempt,
                                            SharedControlPlane, WorkerExecutor)
        from tests.test_r17_orchestration_core import _sample_task
        proj = Path(tempfile.mkdtemp(prefix="r17-b07-b01-proj-"))
        task = _sample_task(operation="start")
        task["authority"]["execution_tier"] = "LOCAL_TRUSTED_OWNER"
        task["authority"]["approval_epoch"] = None
        task["payload"]["expected_artifacts"] = ["result.json"]
        grant = HostAttempt(task, "codex/gpt-6.1-sol", None)
        runtime = WorkerExecutor(proj, lookup=lambda _: grant, bindings=lambda: {},
                                 control_plane=SharedControlPlane())
        calls = []

        def fake_request(self, task, binding, test):
            return dict(task["identity"], project=str(proj),
                        model=task["target"]["model_id"],
                        execution_tier=task["authority"]["execution_tier"],
                        expected_artifacts=["result.json"])

        def fake_worker(request, **kwargs):
            calls.append(request["task_id"])
            return {"schema": "agenthub.worker-result/1",
                    "task_id": request["task_id"], "plan_id": request["plan_id"],
                    "step_id": request["step_id"], "run_id": request["run_id"],
                    "attempt_id": request["attempt_id"], "client_id": "codex-deep",
                    "status": "UNCERTAIN", "reason_code": "UNKNOWN_REQUIRES_RECONCILE",
                    "test_only": False, "requested_model": request["model"],
                    "launch_started": None, "artifacts": [], "usage": None}

        with patch("agenthub_orchestration.runtime.resolve_execution_resource",
                   return_value={"binding_key": "codex/gpt-6.1-sol",
                                 "execution_class": "AGENT_RUNTIME",
                                 "agent_runtime": {"adapter_id": "codex-deep-adapter"}}), \
                patch.object(WorkerExecutor, "_request", fake_request), \
                patch("agenthub_orchestration.dispatch.execute_owner_step", fake_worker):
            try:
                result = runtime.execute("TASK-001", caller_id="leader-main",
                                         layer="LIGHTWEIGHT_INVOKE")
            except ContractValidationError as exc:
                # Newer contract layer refuses the epoch-less task at validation
                # time instead of returning a BLOCKED envelope. Both are fail-closed.
                self.assertEqual(exc.reason_code, "APPROVAL_EPOCH_REQUIRED")
            else:
                self.assertEqual(result["status"], "BLOCKED")
                self.assertEqual(result["reason_code"], "APPROVAL_EPOCH_REQUIRED")
        self.assertEqual(len(calls), 0, "dispatch must not run without a non-empty epoch")

    def test_distinct_task_ids_do_not_share_history_or_export(self):
        from l01 import history
        proj = Path(tempfile.mkdtemp(prefix="r17-b07-b01-hist-"))
        base = {
            "schema": "agenthub.worker-result/1", "task_id": "T/A", "plan_id": "P",
            "step_id": "S", "run_id": "R-A", "attempt_id": "A1",
            "client_id": "codex-deep", "status": "RESULT_READY", "reason_code": "OK",
            "artifacts": [], "usage": {}, "requested_model": "m",
            "reported_model": "m", "result_at": "2026-01-01T00:00:00Z",
        }
        history.append_history(proj, base)
        history.append_history(proj, dict(base, task_id="T_A", run_id="R-B",
                                          attempt_id="B1"))
        self.assertNotEqual(history.history_path(proj, "T/A"),
                            history.history_path(proj, "T_A"))
        entries = history.read_history(proj, "T_A")
        self.assertTrue(entries)
        self.assertTrue(all(e["task_id"] == "T_A" for e in entries))
        exported = history.export_task(proj, "T_A")
        self.assertEqual(exported["task_id"], "T_A")
        self.assertTrue(all(e["task_id"] == "T_A" for e in exported["attempts"]))


if __name__ == "__main__":
    unittest.main()
