"""Offline unit tests for AgentHub v0.5.3 MCP ergonomics, caching, slimming, and MIT license."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from agenthub_workers import agenthub_mcp as mcp, git_context, host_trust, provider_cli as cli, trust_policy

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))


# R17-D05: advisor routes fail closed on an unmeasured quota; these MCP flows
# pin a measured healthy pool so they stay independent from the build machine.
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


class V053McpErgonomicsTests(unittest.TestCase):
    def test_ah_run_local_check_pass_fail_slim_and_security_blocks(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            proj = root / "proj"
            (proj / "tests").mkdir(parents=True)
            (proj / "tests" / "test_ok.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1 + 1, 2)\n",
                encoding="utf-8",
            )
            (proj / "tests" / "test_fail.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n"
                "    def test_noisy_fail(self):\n"
                "        for i in range(120):\n"
                "            print(f'noisy build log line {i} ' + 'x' * 50)\n"
                "        self.assertEqual(1, 2)\n",
                encoding="utf-8",
            )

            # 1. Passing unittest -> 0 tokens, exit_code 0
            passed = mcp.call_tool("ah_run_local_check", {
                "project": str(proj),
                "command": "python -m unittest tests/test_ok.py",
            })["structuredContent"]
            self.assertTrue(passed["ok"])
            self.assertEqual(passed["status"], "PASSED")
            self.assertEqual(passed["exit_code"], 0)
            self.assertEqual(passed["model_requests"], 0)

            # 2. Failing noisy unittest -> slimmed summary capped at max_chars + failed_cases extracted
            failed = mcp.call_tool("ah_run_local_check", {
                "project": str(proj),
                "command": ["python", "-m", "unittest", "tests/test_fail.py"],
                "max_chars": 400,
            })["structuredContent"]
            self.assertFalse(failed["ok"])
            self.assertEqual(failed["status"], "FAILED")
            self.assertNotEqual(failed["exit_code"], 0)
            self.assertLessEqual(len(failed["summary"]), 400)
            self.assertTrue(failed["truncated"])
            self.assertGreater(failed["raw_output_chars"], 400)
            self.assertTrue(any("test_noisy_fail" in c for c in failed["failed_cases"]))
            self.assertEqual(failed["model_requests"], 0)

            # 3. Dangerous commands, shell chaining, inline python -c, and non-allowlisted tools -> BLOCKED
            bad_commands = [
                "rm -rf /",
                "git push origin main",
                "curl https://example.com",
                "pytest -q; whoami",
                "python -c \"print('bypass')\"",
                "powershell -enc ZQBjAGgAbwA=",
                "unlisted_custom_tool --flag",
            ]
            for cmd in bad_commands:
                res = mcp.call_tool("ah_run_local_check", {
                    "project": str(proj),
                    "command": cmd,
                })["structuredContent"]
                self.assertEqual(res["status"], "BLOCKED", f"Expected BLOCKED for {cmd!r}, got {res}")
                self.assertEqual(res["model_requests"], 0)

            # Hard-denied command cannot be allowlisted via allowed_commands
            bypass_attempt = mcp.call_tool("ah_run_local_check", {
                "project": str(proj),
                "command": "rm -rf build",
                "allowed_commands": ["rm"],
            })["structuredContent"]
            self.assertEqual(bypass_attempt["status"], "BLOCKED")

            # 4. Path traversal & sensitive file args -> BLOCKED
            for bad_args in (
                {"project": str(proj), "subdir": "../outside", "command": "pytest -q"},
                {"project": str(proj), "command": "pytest ../secret_tests.py"},
                {"project": str(proj), "command": "git diff .env"},
                {"project": str(proj / "sub" / ".." / ".." / "outside"), "command": "pytest -q"},
            ):
                res = mcp.call_tool("ah_run_local_check", bad_args)["structuredContent"]
                self.assertEqual(res["status"], "BLOCKED", f"Expected BLOCKED for {bad_args!r}, got {res}")
                self.assertEqual(res["model_requests"], 0)

    def test_ah_dispatch_task_tier1_and_tier2_blocks(self):
        from tests.b02_owner import bind_owner, receipt_fields
        self.enterContext(bind_owner())
        from l01 import bridge, runtime_probe

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root, trusted, proj, fake_exe, sha, discover_ok = _setup_trusted_env(root)
            outside = root / "OutsideProj"
            _init_git_repo(outside)
            (outside / "a.py").write_text("x = 1\n", encoding="utf-8")

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=discover_ok), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch.object(runtime_probe, "valid", return_value=True), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA):
                _provision_trust(data_root)
                trust_policy.add_trust_root(
                    trusted,
                    providers=["antigravity-cli"],
                    auto_allow_models=["gemini-4-hydrogen-medium", "claude-sonnet-5-5-medium"],
                    daily_auto_limit=10,
                    data_root=data_root,
                )

                # 1. Dry-run reuses Tier 1 trust-root + git diff context with 0 model calls
                dry = mcp.call_tool("ah_dispatch_task", {
                    "project": str(proj),
                    "prompt": "Fix edge case in add()",
                    "expected_artifacts": ["src/main.py"],
                    "task_kind": "targeted_fix",
                    "dry_run": True,
                })["structuredContent"]
                self.assertTrue(dry["ok"])
                self.assertEqual(dry["status"], "DRY_RUN")
                self.assertEqual(dry["auth_tier"], trust_policy.TIER_1)
                self.assertEqual(dry["auth_source"], "trust_root")
                self.assertIn("src/main.py", dry["inputs"])
                self.assertEqual(dry["model_requests"], 0)

                # 2. Tier 2 blocks: outside trust-root, protected path, sensitive input, heavy model
                tier2_cases = [
                    {"project": str(outside), "prompt": "Edit", "expected_artifacts": ["a.py"]},
                    {"project": str(proj), "prompt": "Add test", "expected_artifacts": ["tests/test_x.py"]},
                    {"project": str(proj), "prompt": "Read env", "inputs": [".env"], "expected_artifacts": ["src/main.py"]},
                    {"project": str(proj), "prompt": "Heavy", "model": "gemini-4-hydrogen-high", "expected_artifacts": ["src/main.py"]},
                ]
                for payload in tier2_cases:
                    blocked = mcp.call_tool("ah_dispatch_task", payload)["structuredContent"]
                    self.assertFalse(blocked["ok"])
                    self.assertEqual(blocked["status"], "BLOCKED")
                    self.assertEqual(blocked["auth_tier"], trust_policy.TIER_2)
                    self.assertEqual(blocked["model_requests"], 0)

                # 3. Tier 1 mocked dispatch executes and reports artifacts + updated quota
                def fake_execute_step(req):
                    out = proj / "src" / "main.py"
                    out.write_text("def add(a: int, b: int) -> int:\n    return int(a) + int(b)\n", encoding="utf-8")
                    return {
                        **receipt_fields(req),
                        "status": "RESULT_READY",
                        "reason_code": "OK",
                        "reported_model": req["model"],
                        "model_match": True,
                        "usage": {"total_tokens": 42},
                        "artifacts": [{"path": "src/main.py", "sha256": "c" * 64, "bytes": 62}],
                    }

                with patch.object(bridge, "execute_step", side_effect=fake_execute_step):
                    res = mcp.call_tool("ah_dispatch_task", {
                        "project": str(proj),
                        "prompt": "Coerce ints in add()",
                        "expected_artifacts": ["src/main.py"],
                        "task_kind": "targeted_fix",
                    })["structuredContent"]
                self.assertTrue(res["ok"])
                self.assertEqual(res["status"], "RESULT_READY")
                self.assertEqual(res["auth_tier"], trust_policy.TIER_1)
                self.assertEqual(res["artifact_paths"], ["src/main.py"])
                self.assertEqual(res["quota_status"]["daily_budget"]["used"], 1)
                # R17-E04: a launch is not a proven provider request.
                self.assertIsNone(res["model_requests"])
                self.assertEqual(res["process_launches"], 1)
                self.assertEqual(
                    res["usage_accounting"]["counters"]["provider_requests"]["state"], "UNKNOWN")

    def test_ah_workflow_run_and_ah_task_status_async(self):
        from l01 import bridge, runtime_probe

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root, trusted, proj, fake_exe, sha, discover_ok = _setup_trusted_env(root)
            outside = root / "Outside"
            _init_git_repo(outside)

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=discover_ok), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch.object(runtime_probe, "valid", return_value=True), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA):
                _provision_trust(data_root)
                trust_policy.add_trust_root(
                    trusted,
                    providers=["antigravity-cli"],
                    auto_allow_models=["gemini-4-hydrogen-medium", "claude-sonnet-5-5-medium"],
                    daily_auto_limit=10,
                    data_root=data_root,
                )

                # Synchronous security blocks before spawning background job
                bad_cmd = mcp.call_tool("ah_workflow_run", {
                    "project": str(proj),
                    "prompt": "Update",
                    "expected_artifacts": ["src/main.py"],
                    "verify_cmd": "rm -rf /",
                })["structuredContent"]
                self.assertEqual(bad_cmd["status"], "BLOCKED")
                self.assertEqual(bad_cmd["reason_code"], "DANGEROUS_COMMAND_BLOCKED")

                unauth = mcp.call_tool("ah_workflow_run", {
                    "project": str(outside),
                    "prompt": "Update",
                    "expected_artifacts": ["src/main.py"],
                })["structuredContent"]
                self.assertEqual(unauth["status"], "BLOCKED")

                def fake_execute_step(req):
                    if req["step_id"] == "implement":
                        (proj / "src" / "main.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
                    elif req["step_id"] == "independent_review":
                        out = proj / "outputs" / "review_report.md"
                        out.parent.mkdir(parents=True, exist_ok=True)
                        out.write_text("# Review\nNo High/Medium/Low findings.\n", encoding="utf-8")
                    return {
                        "status": "RESULT_READY",
                        "reason_code": "OK",
                        "reported_model": req["model"],
                        "model_match": True,
                        "actual_model_requests": 1,
                        "usage": {"total_tokens": 25},
                        "artifacts": [{"path": r, "sha256": "d" * 64, "bytes": 32} for r in req["expected_artifacts"]],
                    }

                with patch.object(bridge, "execute_step", side_effect=fake_execute_step):
                    accepted = mcp.call_tool("ah_workflow_run", {
                        "project": str(proj),
                        "prompt": "Update add()",
                        "expected_artifacts": ["src/main.py"],
                        "verify_cmd": "python -m compileall -q src",
                        "review_artifact": "outputs/review_report.md",
                    })["structuredContent"]
                    self.assertTrue(accepted["ok"])
                    self.assertEqual(accepted["status"], "ACCEPTED")
                    self.assertEqual(accepted["model_requests"], 0)
                    run_id = accepted["run_id"]

                    terminal = None
                    for _ in range(100):
                        polled = mcp.call_tool("ah_task_status", {"run_id": run_id})["structuredContent"]
                        if polled["status"] in ("SUCCEEDED", "FAILED", "BLOCKED"):
                            terminal = polled
                            break
                        time.sleep(0.05)

                self.assertIsNotNone(terminal)
                self.assertEqual(terminal["status"], "SUCCEEDED", terminal)
                self.assertEqual(terminal["final_report_path"], "outputs/review_report.md")
                self.assertTrue(terminal["final_report_exists"])
                self.assertEqual(terminal["completed_stages"], ["implement", "verify", "independent_review"])
                self.assertEqual(terminal["workflow_model_requests"], 2)
                self.assertEqual(terminal["model_requests"], 0)
                self.assertTrue((data_root / "state" / "mcp_workflows" / f"{run_id}.json").is_file())

                listed = mcp.call_tool("ah_task_status", {})["structuredContent"]
                self.assertTrue(listed["ok"])
                self.assertTrue(any(t["run_id"] == run_id for t in listed["tasks"]))

                bad_id = mcp.call_tool("ah_task_status", {"run_id": "../escape"})
                self.assertTrue(bad_id["isError"])

    def test_review_cache_hit_force_refresh_and_invalidation(self):
        from l01 import bridge, runtime_probe

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root, trusted, proj, fake_exe, sha, discover_ok = _setup_trusted_env(root)
            calls = []

            def fake_execute_step(req):
                calls.append(req["model"])
                out = proj / "outputs" / "review_report.md"
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(f"# Review #{len(calls)}\nNo High/Medium/Low findings.\n", encoding="utf-8")
                return {
                    "status": "RESULT_READY",
                    "reason_code": "OK",
                    "reported_model": req["model"],
                    "model_match": True,
                    "usage": {"total_tokens": 30},
                    "artifacts": [{"path": "outputs/review_report.md", "sha256": "e" * 64, "bytes": 45}],
                }

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=discover_ok), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch.object(runtime_probe, "valid", return_value=True), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA), \
                    patch.object(bridge, "execute_step", side_effect=fake_execute_step):
                _provision_trust(data_root)
                trust_policy.add_trust_root(
                    trusted,
                    providers=["antigravity-cli"],
                    auto_allow_models=["claude-sonnet-5-5-medium", "gemini-4-hydrogen-medium"],
                    daily_auto_limit=20,
                    data_root=data_root,
                )

                # 1st call -> cache miss (1 model request)
                r1 = mcp.call_tool("ah_review_git_diff", {"project": str(proj)})["structuredContent"]
                self.assertEqual(r1["status"], "RESULT_READY")
                self.assertFalse(r1["cache_hit"])
                # R17-E04: execution happened, provider requests are unproven.
                self.assertIsNone(r1["model_requests"])
                self.assertEqual(
                    r1["usage_accounting"]["counters"]["provider_requests"]["state"], "UNKNOWN")
                self.assertEqual(len(calls), 1)

                # Delete local report to prove cache hit restores it cleanly
                (proj / "outputs" / "review_report.md").unlink()

                # 2nd identical call -> 0-Token cache hit
                r2 = mcp.call_tool("ah_review_git_diff", {"project": str(proj)})["structuredContent"]
                self.assertEqual(r2["status"], "RESULT_READY")
                self.assertTrue(r2["cache_hit"])
                self.assertEqual(r2["reason_code"], "CACHE_HIT")
                self.assertEqual(r2["model_requests"], 0)
                self.assertEqual(len(calls), 1)
                self.assertTrue((proj / "outputs" / "review_report.md").is_file())

                # force_refresh=True -> bypasses cache
                r3 = mcp.call_tool("ah_review_git_diff", {"project": str(proj), "force_refresh": True})["structuredContent"]
                self.assertFalse(r3["cache_hit"])
                self.assertIsNone(r3["model_requests"])
                self.assertEqual(len(calls), 2)

                # Changing focus (prompt_hash) invalidates cache
                r4 = mcp.call_tool("ah_review_git_diff", {"project": str(proj), "focus": "concurrency"})["structuredContent"]
                self.assertFalse(r4["cache_hit"])
                self.assertEqual(len(calls), 3)

                # Changing source file (diff_hash) invalidates cache
                (proj / "src" / "main.py").write_text("def add(a: int, b: int) -> int:\n    return a + b + 1\n", encoding="utf-8")
                r5 = mcp.call_tool("ah_review_git_diff", {"project": str(proj)})["structuredContent"]
                self.assertFalse(r5["cache_hit"])
                self.assertEqual(len(calls), 4)

    def test_git_context_two_hop_dependency_slimming_and_bounds(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td).resolve()
            _init_git_repo(repo)
            (repo / "pkg").mkdir()
            (repo / "include").mkdir()

            # Build a bulky depth-2 Python dependency with class, methods, and large bodies
            bulky_body = "    x = 0\n" + ("    x += 1\n" * 120) + "    return x\n"
            (repo / "pkg" / "deep_impl.py").write_text(
                "DEFAULT_LIMIT = 100\n\n"
                "class Engine:\n"
                "    def compute(self, val: int) -> int:\n"
                + bulky_body
                + "\ndef helper_fn(name: str) -> str:\n"
                "    msg = name.strip()\n"
                + ("    msg = msg + '.'\n" * 80)
                + "    return msg\n",
                encoding="utf-8",
            )
            (repo / "pkg" / "mid.py").write_text(
                "from .deep_impl import Engine, helper_fn\n\ndef run() -> int:\n    return Engine().compute(1)\n",
                encoding="utf-8",
            )
            (repo / "pkg" / "app.py").write_text(
                "from .mid import run\n\nprint(run())\n",
                encoding="utf-8",
            )
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "base")
            (repo / "pkg" / "app.py").write_text("from .mid import run\n\nRES = run()\n", encoding="utf-8")

            ctx_sum = git_context.collect_git_diff_context(repo, include_deps=True, dep_summary_mode="summary")
            self.assertEqual(ctx_sum["changed_files"], ["pkg/app.py"])
            self.assertIn("pkg/mid.py", ctx_sum["inputs"])
            self.assertNotIn("pkg/deep_impl.py", ctx_sum["inputs"])
            self.assertIn("pkg/deep_impl.py", ctx_sum["summarized_dependencies"])
            self.assertIn("pkg/deep_impl.py", ctx_sum["dependency_files"])
            self.assertGreater(ctx_sum["summary_stats"]["saved_bytes"], 500)
            summary_text = ctx_sum["dependency_summaries"][0]["summary"]
            self.assertIn("class Engine:", summary_text)
            self.assertIn("def compute(self, val: int) -> int:", summary_text)
            self.assertIn("def helper_fn(name: str) -> str:", summary_text)
            self.assertNotIn("x += 1", summary_text)

            ctx_full = git_context.collect_git_diff_context(repo, include_deps=True, dep_summary_mode="full")
            self.assertIn("pkg/deep_impl.py", ctx_full["inputs"])
            self.assertEqual(ctx_full["dependency_summaries"], [])
            self.assertLess(ctx_sum["total_bytes"], ctx_full["total_bytes"])
            self.assertLessEqual(len(ctx_sum["inputs"]) + len(ctx_sum["summarized_dependencies"]), 24)
            self.assertLessEqual(ctx_sum["total_bytes"], 512 * 1024)

    def test_mit_license_and_release_guard_unblocked(self):
        import release_guard

        lic = ROOT / "LICENSE"
        self.assertTrue(lic.is_file())
        self.assertIn("MIT License", lic.read_text(encoding="utf-8"))

        state = release_guard.license_state(ROOT)
        self.assertEqual(state["spdx"], "MIT")
        self.assertEqual(state["status"], "DECLARED")

        # The developer checkout can contain the interpreter used by run_tests.
        # Check the actual staged package, including the no-shipped-venv rule.
        import build_release
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "candidate"
            build_release.build(ROOT, stage, "0.6.0-preview-candidate",
                                edition="candidate", build_id="test-mit", channel="preview")
            self.assertFalse((stage / ".venv").exists())
            rep = release_guard.guard(stage, mode="package", require_license=True)
        self.assertTrue(rep["ok"], rep.get("findings"))
        self.assertEqual(rep["blocking_total"], 0)
        codes = {f["code"] for f in rep["findings"]}
        self.assertIn("LICENSE_OK", codes)
        self.assertNotIn("LICENSE_UNRESOLVED", codes)


if __name__ == "__main__":
    unittest.main()
