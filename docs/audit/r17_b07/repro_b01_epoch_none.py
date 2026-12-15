#!/usr/bin/env python3
"""Repro: LIGHTWEIGHT_INVOKE passes the epoch gate when both epochs are None.

HostAttempt.current_epoch defaults to None and authority.approval_epoch is only
required for FULL_GOVERNANCE.  For an owner-tier LIGHTWEIGHT_INVOKE task,
None == None therefore passes runtime.py's epoch comparison and dispatch is called.

Run against B01 or the merge worktree:
    python -B audit/r17_b07/repro_b01_epoch_none.py --repo <repo-root>
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    args = ap.parse_args()
    repo = Path(args.repo).resolve()
    sys.path.insert(0, str(repo))
    os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
    os.environ["AGENTHUB_TEST_DATA_ROOT"] = tempfile.mkdtemp(prefix="r17-b07-epoch-data-")

    from agenthub_orchestration import HostAttempt, SharedControlPlane, WorkerExecutor
    from tests.test_r17_orchestration_core import _sample_task

    proj = Path(tempfile.mkdtemp(prefix="r17-b07-epoch-proj-"))
    task = _sample_task(operation="start")
    task["authority"]["execution_tier"] = "LOCAL_TRUSTED_OWNER"
    task["authority"]["approval_epoch"] = None
    task["payload"]["expected_artifacts"] = ["result.json"]
    grant = HostAttempt(task, "codex/gpt-6.1-sol", None)
    runtime = WorkerExecutor(proj, lookup=lambda _: grant, bindings=lambda: {},
                             control_plane=SharedControlPlane())
    calls: list[str] = []

    def fake_request(self, task, binding, test):
        return dict(task["identity"], project=str(proj),
                    model=task["target"]["model_id"],
                    execution_tier=task["authority"]["execution_tier"],
                    expected_artifacts=["result.json"])

    def fake_worker(request, **kwargs):
        calls.append(request["task_id"])
        return {
            "schema": "agenthub.worker-result/1",
            "task_id": request["task_id"], "plan_id": request["plan_id"],
            "step_id": request["step_id"], "run_id": request["run_id"],
            "attempt_id": request["attempt_id"], "client_id": "codex-deep",
            "status": "UNCERTAIN", "reason_code": "UNKNOWN_REQUIRES_RECONCILE",
            "test_only": False, "requested_model": request["model"],
            "launch_started": None, "artifacts": [], "usage": None,
        }

    with patch("agenthub_orchestration.runtime.resolve_binding",
               return_value={"binding_key": "codex/gpt-6.1-sol",
                             "agent_runtime": {"adapter_id": "codex-deep-adapter"}}), \
            patch.object(WorkerExecutor, "_request", fake_request), \
            patch("agenthub_orchestration.dispatch.execute_owner_step", fake_worker):
        result = runtime.execute("TASK-001", caller_id="leader-main",
                                 layer="LIGHTWEIGHT_INVOKE")
    print({
        "task_approval_epoch": task["authority"]["approval_epoch"],
        "grant_current_epoch": grant.current_epoch,
        "dispatch_calls": len(calls),
        "result_status": result["status"],
        "result_reason": result["reason_code"],
    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
