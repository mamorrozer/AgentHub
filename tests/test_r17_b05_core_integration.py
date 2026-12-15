"""R17-B05 joint integration regressions across B01, B03, and B06 invariants."""
from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from agenthub_orchestration import (
    ContractValidationError,
    dispatch,
    lifecycle,
)
from agenthub_workers import agenthub_mcp, provider_cli, trust_policy


class B05CoreIntegrationTests(unittest.TestCase):
    def test_lifecycle_allows_start_to_uncertain_and_forbids_replay(self):
        lifecycle.validate_transition("PREPARED", "UNCERTAIN", operation="start")
        with self.assertRaises(ContractValidationError) as ctx:
            lifecycle.validate_transition("UNCERTAIN", "RUNNING", operation="start")
        self.assertEqual(ctx.exception.reason_code, "UNCERTAIN_REPLAY_FORBIDDEN")

    def test_provider_cli_and_owner_dispatch_single_debit_and_refund_rules(self):
        from l01 import bridge

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            cases = [
                # (bridge_result, expect_refund)
                ({"status": "UNCERTAIN", "reason_code": "POLL_FAILED", "usage": None}, False),
                ({"status": "UNCERTAIN", "reason_code": "START_ACK_LOST", "usage": {}}, False),
                ({"status": "REJECTED", "reason_code": "ARTIFACT_REJECTED", "launch": {"status": "RUNNING"}}, False),
                ({"status": "REJECTED", "reason_code": "ARTIFACT_REJECTED", "launch_started": True}, False),
                ({"status": "BLOCKED", "reason_code": "POLICY_DENIED", "launch_started": False}, True),
                ({"status": "FAILED", "reason_code": "START_FAILED"}, True),
                ({"status": "FAILED", "reason_code": "UNAUTHENTICATED", "launch_started": True, "usage": {}}, True),
                ({"status": "FAILED", "reason_code": "UNAUTHENTICATED", "usage": {"total_tokens": 5}}, False),
            ]
            for idx, (bridge_result, expect_refund) in enumerate(cases):
                with self.subTest(idx=idx, bridge_result=bridge_result):
                    token = {"debit_id": f"d-{idx}"}
                    with patch.object(trust_policy, "daily_admission", return_value=nullcontext(token)) as admit, \
                            patch.object(trust_policy, "refund_daily_debit") as refund, \
                            patch.object(bridge, "execute_step", return_value=dict(bridge_result)), \
                            patch.object(provider_cli.verification, "budget", return_value={}):
                        provider_cli._execute_single_run(
                            project=root,
                            provider="codex",
                            client_key="codex",
                            model="gpt-6.1-sol",
                            effort=None,
                            prompt_text="test",
                            input_relpaths=[],
                            expected_artifacts=["out.txt"],
                            timeout=10,
                        )
                    admit.assert_called_once()
                    if expect_refund:
                        refund.assert_called_once_with(token)
                    else:
                        refund.assert_not_called()

    def test_mcp_task_status_combines_b06_unowned_projection_and_b01_uncertain_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp).resolve()
            sdir = data_root / "state" / "mcp_workflows"
            sdir.mkdir(parents=True, exist_ok=True)
            run_id = "wf-b05-unowned01"
            (sdir / f"{run_id}.json").write_text(
                json.dumps({
                    "run_id": run_id,
                    "status": "RUNNING",
                    "project": str(data_root / "proj"),
                    "current_stage": "implement",
                    "completed_stages": [],
                    "created_at": "2026-12-15T00:00:00Z",
                    "updated_at": "2026-12-15T00:00:01Z",
                }),
                encoding="utf-8",
            )
            with patch.object(agenthub_mcp, "_resolve_data_root_safe", return_value=data_root), \
                    patch.dict(agenthub_mcp._ASYNC_TASKS, {}, clear=True):
                resp = agenthub_mcp._handle_ah_task_status({"run_id": run_id})["structuredContent"]
            self.assertEqual(resp["status"], "UNCERTAIN")
            self.assertFalse(resp["replay_allowed"])
            self.assertTrue(resp["reconcile_required"])
            with patch.object(agenthub_mcp, "_resolve_data_root_safe", return_value=data_root), \
                    patch.dict(agenthub_mcp._ASYNC_TASKS, {}, clear=True):
                listed = agenthub_mcp._handle_ah_task_status({})["structuredContent"]["tasks"]
            row = next(t for t in listed if t["run_id"] == run_id)
            self.assertEqual(row["status"], "UNCERTAIN")
            self.assertEqual(row["reason_code"], "WORKFLOW_OWNER_UNVERIFIED")

    def test_a11_quota_posture_rejects_nonfinite_and_out_of_range_values(self):
        from agenthub_workers import agy_quota

        # C05: corrupt/out-of-range cache values are UNKNOWN, not NORMAL.
        for bad in (float("nan"), float("inf"), float("-inf"), -1, -0.1, 100.1):
            with self.subTest(bad=bad):
                posture = agy_quota.evaluate_quota_posture({
                    "gemini": {"remaining_pct": bad},
                    "claude_gpt": {"remaining_pct": bad},
                })
                self.assertEqual(posture, {
                    "mode": "UNKNOWN",
                    "thin_hub_recommended": None,
                    "advisor_circuit_open": None,
                })
        # A11: bools and non-numeric strings stay "absent", not invalid.
        for absent in (True, False, "10"):
            with self.subTest(absent=absent):
                posture = agy_quota.evaluate_quota_posture({
                    "gemini": {"remaining_pct": absent},
                    "claude_gpt": {"remaining_pct": absent},
                })
                self.assertEqual(posture, {
                    "mode": "NORMAL",
                    "thin_hub_recommended": False,
                    "advisor_circuit_open": False,
                })

        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp)
            cache = agy_quota._resolve_cache_path(data_root)
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(
                json.dumps({
                    "status": "ok",
                    "gemini": {"remaining_pct": -5},
                    "claude_gpt": {"remaining_pct": 50},
                }),
                encoding="utf-8",
            )
            fresh = agy_quota._unknown_result("refetched")
            with patch.object(agy_quota, "fetch_agy_usage", return_value=fresh) as fetch:
                got = agy_quota.get_live_quota(data_root=data_root, ttl_seconds=60.0)
            fetch.assert_called_once()
            self.assertEqual(got["status"], "UNKNOWN")
            self.assertIsNone(got["gemini"]["remaining_pct"])


if __name__ == "__main__":
    unittest.main()
