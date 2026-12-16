"""Offline unit tests and real stdio smoke tests for agenthub_workers.agenthub_mcp."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from agenthub_workers import agenthub_mcp as mcp, host_trust, owner_lease, provider_cli as cli

ROOT = Path(__file__).resolve().parents[1]

# R17-D05: the advisor route now fails closed on an unmeasured quota; keep these
# MCP flow tests independent from the build machine's ambient `agy` state.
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


def _init_git_sample(proj: Path) -> None:
    proj.mkdir(parents=True, exist_ok=True)
    _git(proj, "init")
    _git(proj, "config", "user.email", "test@example.com")
    _git(proj, "config", "user.name", "Test User")
    (proj / "include").mkdir()
    (proj / "src").mkdir()
    (proj / "include" / "api.hpp").write_text("#pragma once\nint fn();\n", encoding="utf-8")
    (proj / "src" / "main.cpp").write_text('#include "api.hpp"\nint fn() { return 1; }\n', encoding="utf-8")
    _git(proj, "add", ".")
    _git(proj, "commit", "-m", "init")
    (proj / "src" / "main.cpp").write_text('#include "api.hpp"\nint fn() { return 2; }\n', encoding="utf-8")


def _provision_local_trust(data_root: Path) -> None:
    backend = "windows-job" if os.name == "nt" else "posix-process-group"
    ack = host_trust.expected_acknowledgement(backend)
    host_trust.provision_local_owner_trust(
        data_root=data_root,
        backend=backend,
        allowed_providers=["antigravity-cli", "codex"],
        acknowledgement=ack,
    )


class AgentHubMcpTests(unittest.TestCase):
    def test_tool_surface_is_nineteen_cohesive_tools(self):
        names = [t["name"] for t in mcp.TOOL_DEFINITIONS]
        self.assertEqual(
            names,
            [
                "ah_status",
                "ah_execution_resources",
                "ah_authorize_check",
                "ah_review_git_diff",
                "ah_read_review_report",
                "ah_run_local_check",
                "ah_dispatch_task",
                "ah_workflow_run",
                "ah_task_status",
                "ah_parallel_dispatch",
                "ah_job_submit", "ah_job_status", "ah_job_list", "ah_job_collect",
                "ah_job_verify", "ah_job_cancel", "ah_job_reconcile", "ah_job_rework",
                "ah_job_disconnect",
            ],
        )

    def test_fail_closed_lease_enforcement_and_authorized_review_flow(self):
        from l01 import bridge, runtime_probe
        from personal import quota

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            proj = root / "proj"
            _init_git_sample(proj)

            fake_exe = root / "agy.exe"
            fake_exe.write_bytes(b"agy-binary")
            sha = hashlib.sha256(fake_exe.read_bytes()).hexdigest()
            discover_ok = {"installed": True, "executable": str(fake_exe), "sha256": sha, "pin_ok": True}

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=discover_ok), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA), \
                    patch.object(runtime_probe, "valid", return_value=True):
                _provision_local_trust(data_root)

                # 1. ah_authorize_check must be strictly read-only and report blocked before authorization
                chk_before = mcp.call_tool("ah_authorize_check", {"project": str(proj)})["structuredContent"]
                self.assertTrue(chk_before["ok"])
                self.assertFalse(chk_before["authorized"])
                self.assertIn("OWNER_LEASE_REQUIRED", chk_before["blockers"])
                self.assertFalse((proj / ".agenthub_personal" / "worker_policy.json").exists())

                # 2. ah_review_git_diff without lease/policy -> fail-closed BLOCKED, 0 model requests
                blocked = mcp.call_tool("ah_review_git_diff", {"project": str(proj)})["structuredContent"]
                self.assertFalse(blocked["ok"])
                self.assertEqual(blocked["status"], "BLOCKED")
                self.assertEqual(blocked["model_requests"], 0)
                self.assertTrue(blocked["owner_action_command"])

                # 3. Grant policy, worker profile, budget, and real Ed25519 lease
                (proj / ".agenthub_personal" / "workers").mkdir(parents=True, exist_ok=True)
                (proj / ".agenthub_personal" / "worker_policy.json").write_text(
                    json.dumps({
                        "projects": {
                            proj.name: {
                                "enabled": True,
                                "antigravity": {
                                    "enabled": True,
                                    "auth_status": "logged_in",
                                    "subscription_status": "available",
                                    "models": ["claude-sonnet-5-5-medium"],
                                },
                            }
                        }
                    }),
                    encoding="utf-8",
                )
                (proj / ".agenthub_personal" / "workers" / "antigravity.json").write_text(
                    json.dumps({
                        "enabled": True,
                        "real_mode": True,
                        "real_preflight_approved": True,
                        "execution_tier": "LOCAL_TRUSTED_OWNER",
                        "model": "claude-sonnet-5-5-medium",
                    }),
                    encoding="utf-8",
                )
                quota.grant(str(proj), "antigravity-cli", "execute", 5)
                owner_lease.grant_lease(proj, providers=["antigravity-cli"], hours=8, data_root=data_root)

                chk_after = mcp.call_tool("ah_authorize_check", {"project": str(proj)})["structuredContent"]
                self.assertTrue(chk_after["authorized"])

                # 4. Dry-run returns discovered diff + header without calling bridge
                dry = mcp.call_tool(
                    "ah_review_git_diff",
                    {"project": str(proj), "dry_run": True},
                )["structuredContent"]
                self.assertEqual(dry["status"], "DRY_RUN")
                self.assertEqual(dry["model_requests"], 0)
                self.assertIn("src/main.cpp", dry["git_context"]["changed_files"])
                self.assertIn("include/api.hpp", dry["git_context"]["dependency_files"])

                # 5. Tampered lease fails closed
                store_path = owner_lease.lease_store_path(data_root)
                doc = json.loads(store_path.read_text(encoding="utf-8"))
                doc["leases"][0]["expires_at"] = (
                    datetime.now(timezone.utc) - timedelta(minutes=1)
                ).isoformat().replace("+00:00", "Z")
                store_path.write_text(json.dumps(doc), encoding="utf-8")
                expired = mcp.call_tool("ah_review_git_diff", {"project": str(proj)})["structuredContent"]
                self.assertEqual(expired["status"], "BLOCKED")
                self.assertEqual(expired["reason_code"], "OWNER_LEASE_REQUIRED")

                # Re-grant valid lease and run mocked execute_step
                owner_lease.grant_lease(proj, providers=["antigravity-cli"], hours=8, data_root=data_root)
                captured_req = {}

                def fake_execute_step(req):
                    captured_req.update(req)
                    out = proj / "outputs" / "review_report.md"
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text("# Review\n1. High: check boundary.\n2. Low: style.\n", encoding="utf-8")
                    return {
                        "status": "RESULT_READY",
                        "reason_code": "OK",
                        "reported_model": req["model"],
                        "model_match": True,
                        "artifacts": [{"path": "outputs/review_report.md", "sha256": "b" * 64, "bytes": 46}],
                    }

                with patch.object(bridge, "execute_step", side_effect=fake_execute_step):
                    rev = mcp.call_tool(
                        "ah_review_git_diff",
                        {"project": str(proj), "focus": "memory safety"},
                    )["structuredContent"]
                self.assertTrue(rev["ok"])
                self.assertEqual(rev["status"], "RESULT_READY")
                self.assertIn(mcp.HEADLESS_TOOL_GUARDRAIL, captured_req["prompt"])
                self.assertIn("memory safety", captured_req["prompt"])
                self.assertEqual(
                    [i["source_relpath"] for i in captured_req["inputs"]],
                    ["src/main.cpp", "include/api.hpp"],
                )

                # 6. ah_read_review_report reads report + counts severities + blocks traversal
                rep = mcp.call_tool("ah_read_review_report", {"project": str(proj)})["structuredContent"]
                self.assertTrue(rep["ok"])
                self.assertEqual(rep["summary"]["severity_counts"]["high"], 1)
                self.assertEqual(rep["summary"]["severity_counts"]["low"], 1)

                bad_path = mcp.call_tool(
                    "ah_read_review_report",
                    {"project": str(proj), "report_path": "../secret.txt"},
                )
                self.assertTrue(bad_path["isError"])

    def test_real_stdio_subprocess_smoke(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            data_root.mkdir()
            proj = root / "proj"
            _init_git_sample(proj)
            (proj / "outputs").mkdir(parents=True, exist_ok=True)
            (proj / "outputs" / "review_report.md").write_text(
                "# 跨模型审查报告\n1. Medium: 中文 UTF-8 管道测试。\n",
                encoding="utf-8",
            )

            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "ah_status", "arguments": {}}},
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "ah_authorize_check", "arguments": {"project": str(proj)}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "ah_review_git_diff", "arguments": {"project": str(proj)}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {"name": "ah_read_review_report", "arguments": {"project": str(proj), "max_chars": 512}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "tools/call",
                    "params": {"name": "ah_read_review_report", "arguments": {"project": str(proj), "report_path": "../x.md"}},
                },
                {"jsonrpc": "2.0", "id": 9, "method": "shutdown", "params": {}},
            ]
            env = dict(os.environ)
            env["AGENTHUB_DATA_ROOT_MODE"] = "test"
            env["AGENTHUB_TEST_DATA_ROOT"] = str(data_root)
            env["PYTHONPATH"] = os.pathsep.join([
                str(ROOT),
                str(ROOT / "src"),
                str(ROOT / "client_integration" / "src"),
                str(ROOT / "adapters" / "antigravity" / "src"),
            ])
            proc = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "agenthub_workers.agenthub_mcp"],
                input=("\n".join(json.dumps(r, ensure_ascii=False) for r in reqs) + "\n").encode("utf-8"),
                capture_output=True,
                text=False,
                env=env,
                timeout=20,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
            lines = [ln for ln in proc.stdout.decode("utf-8").splitlines() if ln.strip()]
            resps = [json.loads(ln) for ln in lines]
            self.assertEqual(len(resps), 9)  # notification has no response
            self.assertEqual(resps[0]["result"]["serverInfo"]["name"], "agenthub-mcp")
            tools = [t["name"] for t in resps[2]["result"]["tools"]]
            self.assertEqual(len(tools), 19)
            self.assertIn("ah_execution_resources", tools)
            self.assertTrue(resps[3]["result"]["structuredContent"]["ok"])
            self.assertFalse(resps[4]["result"]["structuredContent"]["authorized"])
            self.assertEqual(resps[5]["result"]["structuredContent"]["status"], "BLOCKED")
            report_sc = resps[6]["result"]["structuredContent"]
            self.assertTrue(report_sc["ok"])
            self.assertIn("中文 UTF-8 管道测试", report_sc["content"])
            self.assertEqual(report_sc["summary"]["severity_counts"]["medium"], 1)
            self.assertTrue(resps[7]["result"]["isError"])

    def test_templates_skill_and_launcher_contracts(self):
        cfg = json.loads((ROOT / "config" / "templates" / "agenthub_mcp.mcp_config.json").read_text(encoding="utf-8"))
        self.assertIn("agenthub", cfg["mcpServers"])
        self.assertEqual("<AGENTHUB_ROOT>/scripts/bin/agenthub-mcp.cmd", cfg["mcpServers"]["agenthub"]["command"])

        skill_text = (ROOT / "adapters" / "antigravity" / "configs" / "skills" / "agenthub-cross-review" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        self.assertTrue(skill_text.startswith("---\nname: agenthub-cross-review\n"))
        self.assertIn("ah_review_git_diff", skill_text)

        cmd_text = (ROOT / "scripts" / "bin" / "agenthub-mcp.cmd").read_text(encoding="utf-8")
        self.assertIn('"%PYEXE%" -B -X utf8 -m agenthub_workers.agenthub_mcp %*', cmd_text)


if __name__ == "__main__":
    unittest.main()
