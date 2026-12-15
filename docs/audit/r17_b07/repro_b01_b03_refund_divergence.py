#!/usr/bin/env python3
"""Repro: B01 dispatch + B03 bridge disagree on a zero-token auth failure after launch.

The merged bridge returns status=BLOCKED, reason=UNAUTHENTICATED, launch_started=True
and releases the L01 quota reservation via release_zero_token_failure.  B01's
execute_owner_step only refunds the daily auto-allow debit when launch_started is
False, so the daily debit is retained even though the quota layer proved the
attempt was non-billable.

Run against the B01+B03 merge worktree:
    python -B audit/r17_b07/repro_b01_b03_refund_divergence.py --repo <repo-root>
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    args = ap.parse_args()
    repo = Path(args.repo).resolve()
    sys.path.insert(0, str(repo))
    os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
    os.environ["AGENTHUB_TEST_DATA_ROOT"] = tempfile.mkdtemp(prefix="r17-b07-refund-data-")

    from agenthub_orchestration import dispatch
    from agenthub_workers import trust_policy
    from l01 import bridge

    refunds: list[dict] = []

    @contextmanager
    def fake_admission(**kwargs):
        yield {"root_id": "r", "date": "2026-01-01", "project": "p",
               "provider": "codex", "model": "m", "attempt_id": "a"}

    def fake_refund(debit):
        refunds.append(debit)

    # This is the exact result shape emitted by the merged bridge when a process
    # started and its poll reported UNAUTHENTICATED with no token report.
    result = {
        "schema": "agenthub.worker-result/1", "status": "BLOCKED",
        "reason_code": "UNAUTHENTICATED", "launch_started": True,
        "usage": None, "artifacts": [],
    }
    request = {
        "project": "p", "client_id": "codex", "model": "m",
        "operation_kind": "coding", "inputs": [], "expected_artifacts": ["a"],
        "attempt_id": "a", "task_id": "T", "plan_id": "P", "step_id": "S", "run_id": "R",
    }
    with patch.object(trust_policy, "daily_admission", fake_admission), \
            patch.object(trust_policy, "refund_daily_debit", fake_refund), \
            patch.object(bridge, "execute_step", return_value=result):
        out = dispatch.execute_owner_step(request)
    from tools.engineering_ops.quota_state import ZERO_TOKEN_NON_BILLABLE_REASONS
    print({
        "result_status": out["status"],
        "result_reason": out["reason_code"],
        "launch_started": out.get("launch_started"),
        "zero_token_reason": "UNAUTHENTICATED" in ZERO_TOKEN_NON_BILLABLE_REASONS,
        "daily_refund_calls": len(refunds),
    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
