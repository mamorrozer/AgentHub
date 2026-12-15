"""Offline unit tests for v0.6.1 dogfood P0 fixes, live agy quota, and circuit breakers."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agenthub_workers import (
    agenthub_mcp as mcp,
    agy_quota,
    host_trust,
    model_routing,
    owner_lease,
    provider_cli as cli,
    trust_policy,
)


def _provision_trust(data_root: Path) -> None:
    backend = "windows-job" if os.name == "nt" else "posix-process-group"
    ack = host_trust.expected_acknowledgement(backend)
    host_trust.provision_local_owner_trust(
        data_root=data_root,
        backend=backend,
        allowed_providers=["antigravity-cli", "codex"],
        acknowledgement=ack,
    )


class V061DogfoodAndQuotaTests(unittest.TestCase):
    def test_local_check_uses_project_venv_and_blocks_traversal(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            proj = root / "SampleProj"
            bin_dir = proj / ".venv" / ("Scripts" if os.name == "nt" else "bin")
            bin_dir.mkdir(parents=True)
            fake_pytest = bin_dir / ("pytest.exe" if os.name == "nt" else "pytest")
            fake_pytest.write_text("", encoding="utf-8")
            fake_python = bin_dir / ("python.exe" if os.name == "nt" else "python3")
            fake_python.write_text("", encoding="utf-8")

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root):
                _provision_trust(data_root)
                trust_policy.add_trust_root(proj, data_root=data_root)

                completed = subprocess.CompletedProcess(args=[str(fake_pytest), "-q"], returncode=0, stdout="2 passed\n", stderr="")
                with patch("agenthub_workers.agenthub_mcp.subprocess.run", return_value=completed) as run_mock:
                    res = mcp._execute_local_check_core(str(proj), ["pytest", "-q"])
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["status"], "PASSED")
                    called_argv = run_mock.call_args[0][0]
                    self.assertEqual(Path(called_argv[0]).resolve(), fake_pytest.resolve())
                    called_env = run_mock.call_args[1]["env"]
                    self.assertTrue(called_env["PATH"].startswith(str(bin_dir.resolve())))

                # Absolute path executable must still be blocked
                blocked = mcp._execute_local_check_core(str(proj), [str(fake_pytest), "-q"])
                self.assertFalse(blocked["ok"])
                self.assertEqual(blocked["reason_code"], "COMMAND_NOT_ALLOWLISTED")

                # Traversal must still be blocked
                trav = mcp._execute_local_check_core(str(proj), ["pytest", "../secret.py"])
                self.assertFalse(trav["ok"])
                self.assertEqual(trav["reason_code"], "PATH_TRAVERSAL_REFUSED")

    def test_trust_root_daily_used_consumes_refunds_and_blocks_at_limit(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            proj = root / "Repo"
            proj.mkdir()

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root):
                _provision_trust(data_root)
                added = trust_policy.add_trust_root(proj, daily_auto_limit=2, data_root=data_root)
                root_id = added.get("root_id") or (added.get("trust_root") or {}).get("root_id")
                self.assertTrue(root_id)
                # Even if an active owner lease exists, trust_root admission must debit daily_used
                owner_lease.grant_lease(proj, providers=["antigravity-cli"], hours=4, data_root=data_root)

                with trust_policy.daily_admission(
                    project=proj, provider="antigravity-cli", model="claude-sonnet-5-5-medium",
                    operation_kind="readonly_review", inputs=[], expected_artifacts=["outputs/review.md"],
                    attempt_id="att-1",
                ) as debit1:
                    self.assertIsNotNone(debit1)
                self.assertEqual(trust_policy.inspect_daily_budget(root_id, 2, data_root=data_root)["used"], 1)

                # Non-billable refund brings used back to 0
                trust_policy.refund_daily_debit(debit1)
                self.assertEqual(trust_policy.inspect_daily_budget(root_id, 2, data_root=data_root)["used"], 0)

                # Consume 2 real slots -> hits daily_auto_limit=2
                for idx in range(2):
                    with trust_policy.daily_admission(
                        project=proj, provider="antigravity-cli", model="claude-sonnet-5-5-medium",
                        operation_kind="readonly_review", inputs=[], expected_artifacts=["outputs/review.md"],
                        attempt_id=f"att-real-{idx}",
                    ):
                        pass
                self.assertEqual(trust_policy.inspect_daily_budget(root_id, 2, data_root=data_root)["used"], 2)

                # Subsequent Tier 0 evaluation must fail closed to Tier 2 (DAILY_AUTO_LIMIT_EXHAUSTED)
                ev = trust_policy.evaluate_tiered_authorization(
                    project=proj, provider="antigravity-cli", model="claude-sonnet-5-5-medium",
                    operation_kind="readonly_review", data_root=data_root,
                )
                self.assertFalse(ev["auto_allowed"])
                self.assertEqual(ev["reason_code"], "DAILY_AUTO_LIMIT_EXHAUSTED")

                # Without owner lease, daily_admission raises DailyAdmissionDenied
                lease_file = owner_lease.lease_store_path(data_root)
                if lease_file and lease_file.exists():
                    lease_file.unlink()
                with self.assertRaises(trust_policy.DailyAdmissionDenied):
                    with trust_policy.daily_admission(
                        project=proj, provider="antigravity-cli", model="claude-sonnet-5-5-medium",
                        operation_kind="readonly_review", inputs=[], expected_artifacts=["outputs/review.md"],
                        attempt_id="att-over",
                    ):
                        pass

    def test_agy_quota_parse_cache_and_graceful_degradation(self):
        sample_payload = {
            "status": "SUCCESS",
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Gemini",
                            "buckets": [
                                {"id": "gemini-4-5h", "window": "5h", "remaining_fraction": 0.25, "reset_time": "2026-12-15T16:00:00Z"},
                                {"id": "gemini-4-7d", "window": "7d", "remaining_fraction": 0.60, "reset_time": "2026-12-20T00:00:00Z"},
                            ],
                        },
                        {
                            "name": "Claude",
                            "buckets": [
                                {"id": "claude-sonnet-5h", "window": "5h", "remaining_fraction": 0.20, "reset_time": "2026-12-15T16:00:00Z"},
                                {"id": "claude-sonnet-7d", "window": "7d", "remaining_fraction": 0.50, "reset_time": "2026-12-20T00:00:00Z"},
                            ],
                        },
                    ]
                }
            },
        }
        parsed = agy_quota.parse_agy_usage(sample_payload)
        self.assertEqual(parsed["status"], "ok")
        self.assertEqual(parsed["gemini"]["remaining_pct"], 25.0)
        self.assertEqual(parsed["gemini"]["5h"]["remaining_pct"], 25.0)
        self.assertEqual(parsed["gemini"]["7d"]["remaining_pct"], 60.0)
        self.assertEqual(parsed["claude_gpt"]["remaining_pct"], 20.0)
        self.assertEqual(parsed["mode"], "THIN_HUB")
        self.assertTrue(parsed["thin_hub_recommended"])
        self.assertTrue(parsed["advisor_circuit_open"])

        with tempfile.TemporaryDirectory() as td:
            data_root = Path(td)
            fake_bin = data_root / ("agy.exe" if os.name == "nt" else "agy")
            fake_bin.write_text("", encoding="utf-8")

            proc_ok = subprocess.CompletedProcess(args=[], returncode=0, stdout=json.dumps(sample_payload).encode("utf-8"))
            with patch("agenthub_workers.agy_quota._resolve_pinned_agy", return_value=(fake_bin, None)), \
                    patch("agenthub_workers.agy_quota.subprocess.run", return_value=proc_ok) as run_mock:
                first = agy_quota.get_live_quota(data_root=data_root, ttl_seconds=60.0)
                self.assertEqual(first["status"], "ok")
                self.assertFalse(first["cache_hit"])
                self.assertTrue((data_root / "cache" / "agy_usage.json").is_file())

                # Second call within 60s hits cache without spawning subprocess
                second = agy_quota.get_live_quota(data_root=data_root, ttl_seconds=60.0)
                self.assertTrue(second["cache_hit"])
                self.assertEqual(run_mock.call_count, 1)

            # Timeout / failure degrades gracefully to UNKNOWN
            with patch("agenthub_workers.agy_quota._resolve_pinned_agy", return_value=(fake_bin, None)), \
                    patch("agenthub_workers.agy_quota.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="agy", timeout=1)):
                degraded = agy_quota.get_live_quota(data_root=data_root, force_refresh=True)
                self.assertEqual(degraded["status"], "UNKNOWN")
                self.assertEqual(degraded["reason"], "timeout")
                self.assertEqual(degraded["mode"], "NORMAL")

    def test_model_routing_quota_circuit_breaker_and_override(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            low_quota = {
                "status": "ok",
                "gemini": {"remaining_pct": 24.0},
                "claude_gpt": {"remaining_pct": 18.0},
            }
            blocked = model_routing.resolve_provider_and_model(
                project=proj, provider="antigravity-cli", model="claude-sonnet-5-5-medium",
                role="review", needs_review=True, live_quota=low_quota,
            )
            self.assertTrue(blocked["blocked"])
            self.assertEqual(blocked["reason_code"], "ADVISOR_QUOTA_CIRCUIT_OPEN")
            self.assertTrue(blocked["thin_hub_recommended"])
            self.assertEqual(blocked["quota_mode"], "THIN_HUB")

            overridden = model_routing.resolve_provider_and_model(
                project=proj, provider="antigravity-cli", model="claude-sonnet-5-5-medium",
                role="review", needs_review=True, force_override=True, live_quota=low_quota,
            )
            self.assertFalse(overridden["blocked"])
            self.assertEqual(overridden["model"], "claude-sonnet-5-5-medium")
            self.assertTrue(overridden["model_router"]["quota_override"])

    def test_workflow_run_rework_circuit_breaker_after_3_rounds(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td).resolve()
            (proj / "src").mkdir()
            (proj / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")

            args = SimpleNamespace(
                project=str(proj),
                provider="antigravity-cli",
                implement_model="gemini-4-hydrogen-medium",
                review_model="claude-sonnet-5-5-medium",
                review_artifact="",
                verify_cmd="pytest -q",
                auto_repair=True,
                review_only=False,
                expected_artifact=["src/app.py"],
                task_kind="coding",
                risk="low",
                prompt="Fix app",
                input=["src/app.py"],
                from_git_diff=None,
                include_deps=False,
                dep_summary_mode="summary",
                max_files=8,
                max_total_bytes=65536,
                timeout=30,
                verify_timeout=30,
                escalation_threshold=5,
                max_rework_rounds=3,
                effort=None,
            )
            route_ok = {
                "ok": True,
                "blocked": False,
                "provider": "antigravity-cli",
                "client_key": "antigravity",
                "model": "gemini-4-hydrogen-medium",
                "cost_tier": "balanced_coding",
                "model_router": {"decision": "BYPASS", "code": "OK"},
            }
            pre_ok = {"allowed_models": {"gemini-4-hydrogen-medium", "claude-sonnet-5-5-medium"}, "checks": {}}
            run_ok = {"status": "RESULT_READY", "reason_code": "OK", "artifacts": [{"path": "src/app.py"}]}
            verify_fail = {"ok": False, "exit_code": 1, "output_tail": "FAILED test_x"}

            with patch("agenthub_workers.model_routing.resolve_provider_and_model", return_value=route_ok), \
                    patch("agenthub_workers.provider_cli._check_run_prerequisites", return_value=(True, pre_ok)), \
                    patch("agenthub_workers.provider_cli._ensure_project_authorized_and_leased", return_value={}), \
                    patch("agenthub_workers.provider_cli._execute_single_run", return_value=run_ok), \
                    patch("agenthub_workers.provider_cli._run_local_verify_cmd", return_value=verify_fail):
                res = cli.cmd_workflow_run(args)
                self.assertEqual(res["status"], "FAILED")
                self.assertEqual(res["reason_code"], "REWORK_CIRCUIT_BREAKER")
                self.assertEqual(res["rework_rounds"], 3)
                self.assertEqual(res["max_rework_rounds"], 3)
                self.assertEqual(len(res["rework_failures"]), 3)


if __name__ == "__main__":
    unittest.main()
