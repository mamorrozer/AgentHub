"""Offline unit tests for AgentHub v0.6.0 cost-aware routing, escalation, precheck, and severity filter."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agenthub_workers import agenthub_mcp as mcp, host_trust, provider_cli as cli, trust_policy


# R17-D05: advisor routes now fail closed on an unmeasured quota. These tests
# exercise real CLI/MCP routing, so they must supply a measured pool instead of
# depending on whatever `agy usage` happens to return on the build machine.
_HEALTHY_QUOTA = {
    "status": "ok",
    "gemini": {"remaining_pct": 90.0},
    "claude_gpt": {"remaining_pct": 90.0},
}


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_git_repo(proj: Path) -> None:
    proj.mkdir(parents=True, exist_ok=True)
    _git(proj, "init")
    _git(proj, "config", "user.email", "test@example.com")
    _git(proj, "config", "user.name", "Test User")


def _provision_trust(data_root: Path) -> None:
    backend = "windows-job" if os.name == "nt" else "posix-process-group"
    ack = host_trust.expected_acknowledgement(backend)
    host_trust.provision_local_owner_trust(
        data_root=data_root,
        backend=backend,
        allowed_providers=["antigravity-cli", "codex"],
        acknowledgement=ack,
    )


def _setup_trusted_env(root: Path):
    data_root = root / "data"
    trusted = root / "Workspace"
    proj = trusted / "app"
    _init_git_repo(proj)
    (proj / "src").mkdir()
    (proj / "src" / "main.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    _git(proj, "add", ".")
    _git(proj, "commit", "-m", "init")
    (proj / "src" / "main.py").write_text("def add(a: int, b: int) -> int:\n    return a + b + 0\n", encoding="utf-8")

    fake_exe = root / "agy.exe"
    fake_exe.write_bytes(b"agy-binary")
    sha = hashlib.sha256(fake_exe.read_bytes()).hexdigest()
    discover_ok = {"installed": True, "executable": str(fake_exe), "sha256": sha, "pin_ok": True}
    return data_root, trusted, proj, fake_exe, sha, discover_ok


class V060CostRouterTests(unittest.TestCase):
    def test_auto_three_tier_model_selection_mcp_and_cli(self):
        from tests.b02_owner import bind_owner
        self.enterContext(bind_owner())
        from l01 import bridge, runtime_probe

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root, trusted, proj, fake_exe, sha, discover_ok = _setup_trusted_env(root)

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=discover_ok), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch.object(runtime_probe, "valid", return_value=True), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA):
                _provision_trust(data_root)
                trust_policy.add_trust_root(trusted, providers=["antigravity-cli"], daily_auto_limit=50, data_root=data_root)

                # 1. MCP Lightweight -> gemini-4-neon-medium
                for kind in ("add_tests", "docs", "format", "log_summary"):
                    dry_lw = mcp.call_tool("ah_dispatch_task", {
                        "project": str(proj),
                        "task_kind": kind,
                        "prompt": f"Run {kind}",
                        "expected_artifacts": ["outputs/out.md"],
                        "provider": "auto",
                        "model": "auto",
                        "dry_run": True,
                    })["structuredContent"]
                    self.assertTrue(dry_lw["ok"], dry_lw)
                    self.assertEqual(dry_lw["model"], "gemini-4-neon-medium")
                    self.assertEqual(dry_lw["model_router"]["cost_tier"], "lightweight")

                # 2. MCP Balanced coding -> gemini-4-hydrogen-medium
                for kind in ("coding", "targeted_fix"):
                    dry_bal = mcp.call_tool("ah_dispatch_task", {
                        "project": str(proj),
                        "task_kind": kind,
                        "prompt": "Fix logic",
                        "expected_artifacts": ["src/main.py"],
                        "provider": "auto",
                        "model": "auto",
                        "dry_run": True,
                    })["structuredContent"]
                    self.assertTrue(dry_bal["ok"], dry_bal)
                    self.assertEqual(dry_bal["model"], "gemini-4-hydrogen-medium")
                    self.assertEqual(dry_bal["model_router"]["cost_tier"], "balanced_coding")

                # 3. MCP Review / High-risk -> claude-sonnet-5-5-medium
                dry_rev = mcp.call_tool("ah_review_git_diff", {
                    "project": str(proj),
                    "provider": "auto",
                    "model": "auto",
                    "dry_run": True,
                })["structuredContent"]
                self.assertTrue(dry_rev["ok"], dry_rev)
                self.assertEqual(dry_rev["model"], "claude-sonnet-5-5-medium")
                self.assertEqual(dry_rev["model_router"]["cost_tier"], "review_or_high_risk")

                dry_hr = mcp.call_tool("ah_dispatch_task", {
                    "project": str(proj),
                    "task_kind": "coding",
                    "risk": "high",
                    "prompt": "Sensitive refactor",
                    "expected_artifacts": ["src/main.py"],
                    "provider": "auto",
                    "model": "auto",
                    "dry_run": True,
                })["structuredContent"]
                self.assertEqual(dry_hr["model"], "claude-sonnet-5-5-medium")
                self.assertEqual(dry_hr["model_router"]["cost_tier"], "review_or_high_risk")

                # 4. CLI cmd_run & cmd_workflow_run with "auto"
                seen_models = []

                def fake_execute_step(req):
                    seen_models.append((req["step_id"], req["model"]))
                    for rel in req["expected_artifacts"]:
                        out = proj / rel
                        out.parent.mkdir(parents=True, exist_ok=True)
                        out.write_text("ok\n", encoding="utf-8")
                    return {
                        "status": "RESULT_READY",
                        "reason_code": "OK",
                        "reported_model": req["model"],
                        "model_match": True,
                        "usage": {"total_tokens": 10},
                        "artifacts": [{"path": r, "sha256": "a" * 64, "bytes": 3} for r in req["expected_artifacts"]],
                    }

                with patch.object(bridge, "execute_step", side_effect=fake_execute_step):
                    run_lw = cli.cmd_run(SimpleNamespace(
                        project=str(proj),
                        prompt="Add docs",
                        prompt_file=None,
                        prompt_stdin=False,
                        expected_artifact=["outputs/doc.md"],
                        input=["src/main.py"],
                        from_git_diff=None,
                        provider="auto",
                        model="auto",
                        task_kind="docs",
                        risk="low",
                        effort=None,
                        grant_launches=5,
                        hours=8,
                        timeout=180,
                        yes=True,
                        test_harness=True,
                    ))
                    self.assertEqual(run_lw["status"], "RESULT_READY")
                    self.assertEqual(run_lw["requested_model"], "gemini-4-neon-medium")
                    self.assertEqual(run_lw["model_router"]["cost_tier"], "lightweight")

                    wf_auto = cli.cmd_workflow_run(SimpleNamespace(
                        project=str(proj),
                        prompt="Implement feature",
                        prompt_file=None,
                        prompt_stdin=False,
                        expected_artifact=["src/main.py"],
                        input=None,
                        from_git_diff="AUTO",
                        max_diff_files=24,
                        max_diff_bytes=524288,
                        no_diff_deps=False,
                        review_input=None,
                        review_artifact="outputs/review_report.md",
                        verify_cmd=None,
                        verify_timeout=30,
                        auto_repair=False,
                        provider="auto",
                        implement_model="auto",
                        review_model="auto",
                        task_kind="coding",
                        risk="low",
                        effort=None,
                        grant_launches=5,
                        hours=8,
                        timeout=180,
                        yes=True,
                        test_harness=True,
                    ))
                    self.assertEqual(wf_auto["status"], "SUCCEEDED")
                    self.assertEqual(wf_auto["model_router"]["implement"]["selected_model"], "gemini-4-hydrogen-medium")
                    self.assertEqual(wf_auto["model_router"]["review"]["selected_model"], "claude-sonnet-5-5-medium")
                    self.assertIn(("implement", "gemini-4-hydrogen-medium"), seen_models)
                    self.assertIn(("independent_review", "claude-sonnet-5-5-medium"), seen_models)

    def test_opted_in_router_applied_and_cannot_bypass_tier2(self):
        from l01 import runtime_probe

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root, trusted, proj, fake_exe, sha, discover_ok = _setup_trusted_env(root)
            outside = root / "OutsideProj"
            _init_git_repo(outside)
            (outside / "a.py").write_text("x = 1\n", encoding="utf-8")

            for target_proj in (proj, outside):
                mr_dir = target_proj / ".agenthub_personal" / "model_router"
                mr_dir.mkdir(parents=True, exist_ok=True)
                (target_proj / ".agenthub_personal" / "model_router.json").write_text(
                    json.dumps({
                        "enabled": True,
                        "defaults": {"allow_subscribed_auto": True},
                    }),
                    encoding="utf-8",
                )
                (mr_dir / "resources.json").write_text(
                    json.dumps({
                        "schema": "agenthub.model_router.catalog/1",
                        "services": [{
                            "channel_id": "antigravity-cli",
                            "model_id": "gemini-4-neon-high",
                            "client_id": "antigravity-cli",
                            "execution_agent": "antigravity",
                            "channel_kind": "CLI",
                            "capabilities": ["text", "code", "review"],
                            "auth": {"state": "VERIFIED"},
                            "quota": {"source": "SUBSCRIPTION", "remaining": 100, "limit": 100},
                            "price": {"model": "SUBSCRIPTION_INCLUDED", "verified": True},
                            "execution": {"verified": True, "auto_executable": True},
                            "availability": "AVAILABLE",
                        }],
                    }),
                    encoding="utf-8",
                )

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=discover_ok), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch.object(runtime_probe, "valid", return_value=True), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA):
                _provision_trust(data_root)
                trust_policy.add_trust_root(trusted, providers=["antigravity-cli"], data_root=data_root)

                # Inside trust-root: router picks verified gemini-4-neon-high, but Tier 2 STILL blocks it!
                blocked_heavy = mcp.call_tool("ah_dispatch_task", {
                    "project": str(proj),
                    "prompt": "Edit code",
                    "expected_artifacts": ["src/main.py"],
                    "provider": "auto",
                    "model": "auto",
                })["structuredContent"]
                self.assertFalse(blocked_heavy["ok"])
                self.assertEqual(blocked_heavy["status"], "BLOCKED")
                self.assertEqual(blocked_heavy["auth_tier"], trust_policy.TIER_2)
                self.assertEqual(blocked_heavy["reason_code"], "MODEL_REQUIRES_TIER2_TTY")
                self.assertTrue(blocked_heavy["model_router"]["applied"])
                self.assertEqual(blocked_heavy["model_router"]["selected_model"], "gemini-4-neon-high")
                self.assertEqual(blocked_heavy["model_requests"], 0)

                # Outside trust-root: router cannot bypass OUTSIDE_TRUST_ROOT Tier 2 gate
                blocked_out = mcp.call_tool("ah_dispatch_task", {
                    "project": str(outside),
                    "prompt": "Edit code",
                    "expected_artifacts": ["a.py"],
                    "provider": "auto",
                    "model": "auto",
                })["structuredContent"]
                self.assertEqual(blocked_out["status"], "BLOCKED")
                self.assertEqual(blocked_out["auth_tier"], trust_policy.TIER_2)
                self.assertEqual(blocked_out["model_requests"], 0)

    def test_router_blocked_decision_fails_closed(self):
        from l01 import runtime_probe

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root, trusted, proj, fake_exe, sha, discover_ok = _setup_trusted_env(root)
            (proj / ".agenthub_personal").mkdir(parents=True, exist_ok=True)
            (proj / ".agenthub_personal" / "model_router.json").write_text(
                json.dumps({"enabled": True, "defaults": {"allow_subscribed_auto": False, "allow_payg_auto": False}}),
                encoding="utf-8",
            )

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=discover_ok), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch.object(runtime_probe, "valid", return_value=True), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA):
                _provision_trust(data_root)
                trust_policy.add_trust_root(trusted, providers=["antigravity-cli"], data_root=data_root)

                for tool_name, args in (
                    ("ah_dispatch_task", {"project": str(proj), "prompt": "Fix", "expected_artifacts": ["src/main.py"]}),
                    ("ah_review_git_diff", {"project": str(proj)}),
                    ("ah_workflow_run", {"project": str(proj), "prompt": "Fix", "expected_artifacts": ["src/main.py"]}),
                ):
                    res = mcp.call_tool(tool_name, args)["structuredContent"]
                    self.assertFalse(res["ok"], res)
                    self.assertEqual(res["status"], "BLOCKED")
                    self.assertEqual(res["model_requests"], 0)
                    self.assertIn("model_router", res)

                cli_blocked = cli.cmd_run(SimpleNamespace(
                    project=str(proj),
                    prompt="Fix",
                    prompt_file=None,
                    prompt_stdin=False,
                    expected_artifact=["src/main.py"],
                    input=["src/main.py"],
                    from_git_diff=None,
                    provider="auto",
                    model="auto",
                    task_kind="coding",
                    risk="low",
                    effort=None,
                    timeout=180,
                ))
                self.assertEqual(cli_blocked["status"], "BLOCKED")
                self.assertEqual(cli_blocked["model_requests"], 0)

    def test_workflow_cost_aware_escalation_and_tier2_gate(self):
        from l01 import bridge, runtime_probe

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root, trusted, proj, fake_exe, sha, discover_ok = _setup_trusted_env(root)
            marker = proj / "src" / "fixed.txt"
            verify_cmd = f'"{sys.executable}" -m py_compile src/main.py'

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=discover_ok), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch.object(runtime_probe, "valid", return_value=True), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA):
                _provision_trust(data_root)
                trust_policy.add_trust_root(trusted, providers=["antigravity-cli"], daily_auto_limit=50, data_root=data_root)

                # Scenario A: 2 consecutive verify failures trigger escalation neon -> claude (existing ladder), which fixes syntax
                calls_a = []

                def fake_exec_a(req):
                    calls_a.append((req["step_id"], req["model"]))
                    if req["step_id"] in ("implement", "repair"):
                        (proj / "src" / "main.py").write_text("def broken(:\n", encoding="utf-8")
                    elif req["step_id"] == "repair_escalated":
                        (proj / "src" / "main.py").write_text("def ok():\n    return 1\n", encoding="utf-8")
                        marker.write_text("fixed\n", encoding="utf-8")
                    return {
                        "status": "RESULT_READY",
                        "reason_code": "OK",
                        "reported_model": req["model"],
                        "model_match": True,
                        "usage": {"total_tokens": 15},
                        "artifacts": [{"path": r, "sha256": "b" * 64, "bytes": 10} for r in req["expected_artifacts"]],
                    }

                with patch.object(bridge, "execute_step", side_effect=fake_exec_a):
                    wf_a = cli.cmd_workflow_run(SimpleNamespace(
                        project=str(proj),
                        prompt="Write helper",
                        prompt_file=None,
                        prompt_stdin=False,
                        expected_artifact=["src/main.py"],
                        input=["src/main.py"],
                        from_git_diff=None,
                        review_input=None,
                        review_artifact="",
                        verify_cmd=verify_cmd,
                        verify_timeout=30,
                        auto_repair=True,
                        escalation_threshold=2,
                        task_kind="docs",
                        risk="low",
                        provider="antigravity-cli",
                        implement_model="auto",
                        review_model="claude-sonnet-5-5-medium",
                        effort=None,
                        grant_launches=10,
                        hours=8,
                        timeout=180,
                        yes=True,
                        test_harness=True,
                    ))
                self.assertEqual(wf_a["status"], "SUCCEEDED", wf_a)
                self.assertTrue(wf_a["escalation"]["triggered"])
                self.assertTrue(wf_a["escalation"]["executed"])
                self.assertEqual(wf_a["escalation"]["from_model"], "gemini-4-neon-medium")
                self.assertEqual(wf_a["escalation"]["to_model"], "claude-sonnet-5-5-medium")
                self.assertEqual(calls_a, [
                    ("implement", "gemini-4-neon-medium"),
                    ("repair", "gemini-4-neon-medium"),
                    ("repair_escalated", "claude-sonnet-5-5-medium"),
                ])

                # Scenario B: Escalation to Tier 2 heavy model (claude-sonnet-5-5-medium -> gemini-4-hydrogen-high) is BLOCKED
                calls_b = []

                def fake_exec_b(req):
                    calls_b.append((req["step_id"], req["model"]))
                    (proj / "src" / "main.py").write_text("def still_broken(:\n", encoding="utf-8")
                    return {
                        "status": "RESULT_READY",
                        "reason_code": "OK",
                        "reported_model": req["model"],
                        "model_match": True,
                        "usage": {"total_tokens": 15},
                        "artifacts": [{"path": r, "sha256": "b" * 64, "bytes": 10} for r in req["expected_artifacts"]],
                    }

                with patch.object(bridge, "execute_step", side_effect=fake_exec_b):
                    wf_b = cli.cmd_workflow_run(SimpleNamespace(
                        project=str(proj),
                        prompt="Write helper",
                        prompt_file=None,
                        prompt_stdin=False,
                        expected_artifact=["src/main.py"],
                        input=["src/main.py"],
                        from_git_diff=None,
                        review_input=None,
                        review_artifact="",
                        verify_cmd=verify_cmd,
                        verify_timeout=30,
                        auto_repair=True,
                        escalation_threshold=2,
                        task_kind="coding",
                        risk="low",
                        provider="antigravity-cli",
                        implement_model="claude-sonnet-5-5-medium",
                        review_model="claude-sonnet-5-5-medium",
                        effort=None,
                        grant_launches=10,
                        hours=8,
                        timeout=180,
                        yes=True,
                        test_harness=True,
                    ))
                self.assertEqual(wf_b["status"], "FAILED")
                self.assertTrue(wf_b["escalation"]["triggered"])
                self.assertFalse(wf_b["escalation"]["executed"])
                self.assertEqual(wf_b["escalation"]["status"], "BLOCKED")
                self.assertEqual(wf_b["escalation"]["to_model"], "gemini-4-hydrogen-high")
                self.assertEqual(wf_b["escalation"]["reason_code"], "MODEL_REQUIRES_TIER2_TTY")
                self.assertNotIn("gemini-4-hydrogen-high", [m for _, m in calls_b])

    def test_precheck_command_short_circuit_and_failure_injection(self):
        from tests.b02_owner import bind_owner, receipt_fields
        self.enterContext(bind_owner())
        from l01 import bridge, runtime_probe

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root, trusted, proj, fake_exe, sha, discover_ok = _setup_trusted_env(root)
            (proj / "tests").mkdir()
            (proj / "tests" / "test_pass.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_p(self): self.assertEqual(1, 1)\n",
                encoding="utf-8",
            )
            (proj / "tests" / "test_fail.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_f(self): self.assertEqual(1, 2)\n",
                encoding="utf-8",
            )

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=discover_ok), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch.object(runtime_probe, "valid", return_value=True), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA):
                _provision_trust(data_root)
                trust_policy.add_trust_root(trusted, providers=["antigravity-cli"], daily_auto_limit=20, data_root=data_root)

                with patch.object(bridge, "execute_step") as mock_exec:
                    # 1. Passing precheck on targeted_fix -> 0-Token SHORT_CIRCUITED
                    sc_disp = mcp.call_tool("ah_dispatch_task", {
                        "project": str(proj),
                        "task_kind": "targeted_fix",
                        "prompt": "Fix failing test",
                        "expected_artifacts": ["src/main.py"],
                        "precheck_command": "python -m unittest tests/test_pass.py",
                    })["structuredContent"]
                    self.assertTrue(sc_disp["ok"])
                    self.assertEqual(sc_disp["status"], "SHORT_CIRCUITED")
                    self.assertEqual(sc_disp["reason_code"], "PRECHECK_ALREADY_GREEN")
                    self.assertEqual(sc_disp["model_requests"], 0)
                    mock_exec.assert_not_called()

                    sc_wf = mcp.call_tool("ah_workflow_run", {
                        "project": str(proj),
                        "task_kind": "targeted_fix",
                        "prompt": "Fix failing test",
                        "expected_artifacts": ["src/main.py"],
                        "precheck_command": "python -m unittest tests/test_pass.py",
                    })["structuredContent"]
                    self.assertEqual(sc_wf["status"], "SHORT_CIRCUITED")
                    self.assertEqual(sc_wf["model_requests"], 0)
                    mock_exec.assert_not_called()

                    # 2. Dangerous precheck command -> BLOCKED
                    blk = mcp.call_tool("ah_dispatch_task", {
                        "project": str(proj),
                        "task_kind": "targeted_fix",
                        "prompt": "Fix",
                        "expected_artifacts": ["src/main.py"],
                        "precheck_command": "rm -rf /",
                    })["structuredContent"]
                    self.assertEqual(blk["status"], "BLOCKED")
                    self.assertEqual(blk["model_requests"], 0)

                # 3. Failing precheck injects slimmed summary into worker prompt
                captured = {}

                def fake_exec(req):
                    captured.update(req)
                    return {
                        **receipt_fields(req),
                        "status": "RESULT_READY",
                        "reason_code": "OK",
                        "reported_model": req["model"],
                        "model_match": True,
                        "usage": {"total_tokens": 12},
                        "artifacts": [{"path": "src/main.py", "sha256": "c" * 64, "bytes": 20}],
                    }

                with patch.object(bridge, "execute_step", side_effect=fake_exec):
                    res_fail = mcp.call_tool("ah_dispatch_task", {
                        "project": str(proj),
                        "task_kind": "targeted_fix",
                        "prompt": "Fix test_f",
                        "expected_artifacts": ["src/main.py"],
                        "precheck_command": "python -m unittest tests/test_fail.py",
                    })["structuredContent"]
                self.assertEqual(res_fail["status"], "RESULT_READY")
                self.assertFalse(res_fail["precheck"]["ok"])
                self.assertIn("0-Token Precheck Failure Summary", captured["prompt"])
                self.assertIn("Do NOT scan unrelated files", captured["prompt"])
                self.assertIn("test_f", captured["prompt"])

                # 4. Non-fix coding task does NOT short-circuit when precheck passes
                with patch.object(bridge, "execute_step", side_effect=fake_exec):
                    res_code = mcp.call_tool("ah_dispatch_task", {
                        "project": str(proj),
                        "task_kind": "coding",
                        "prompt": "Add new feature",
                        "expected_artifacts": ["src/main.py"],
                        "precheck_command": "python -m unittest tests/test_pass.py",
                    })["structuredContent"]
                self.assertEqual(res_code["status"], "RESULT_READY")
                # R17-E04: process launch proved, provider request did not.
                self.assertIsNone(res_code["model_requests"])
                self.assertEqual(res_code["process_launches"], 1)

    def test_ah_read_review_report_severity_filter(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td).resolve() / "proj"
            (proj / "outputs").mkdir(parents=True)
            report = "\n".join([
                "# Code Review Report",
                "",
                "## High",
                "1. High: Null pointer dereference in parser.py.",
                "   Fix: validate header before indexing.",
                "",
                "## Medium",
                "2. Medium: Missing timeout on socket read.",
                "",
                "## Low",
                "3. Low: Minor docstring typo " + ("details " * 40),
                "",
                "## Notes",
                "Verbose background notes " + ("extra " * 40),
            ])
            (proj / "outputs" / "review_report.md").write_text(report, encoding="utf-8")

            hm = mcp.call_tool("ah_read_review_report", {
                "project": str(proj),
                "severity_filter": "high_medium",
            })["structuredContent"]
            self.assertTrue(hm["ok"])
            self.assertEqual(hm["severity_filter"], "high_medium")
            self.assertIn("Null pointer dereference", hm["content"])
            self.assertIn("Missing timeout", hm["content"])
            self.assertNotIn("docstring typo", hm["content"])
            self.assertNotIn("Verbose background notes", hm["content"])
            self.assertGreater(hm["filter_stats"]["saved_chars"], 200)

            hi = mcp.call_tool("ah_read_review_report", {
                "project": str(proj),
                "severity_filter": "high",
            })["structuredContent"]
            self.assertIn("Null pointer dereference", hi["content"])
            self.assertNotIn("Missing timeout", hi["content"])

            all_rep = mcp.call_tool("ah_read_review_report", {
                "project": str(proj),
                "severity_filter": "all",
            })["structuredContent"]
            self.assertIn("docstring typo", all_rep["content"])
            self.assertEqual(all_rep["filter_stats"]["saved_chars"], 0)


if __name__ == "__main__":
    unittest.main()
