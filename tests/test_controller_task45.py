# -*- coding: utf-8 -*-
"""Unit & integration tests for TASK45 AgentHub Controller, CLI, MCP, Scheduler,
Session Index, Compact Handoff, and TASK46 Adapter Extension Contract."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

V14_ROOT = Path(__file__).resolve().parents[1]
if str(V14_ROOT) not in sys.path:
    sys.path.insert(0, str(V14_ROOT))

from personal import core  # noqa: E402
from personal.controller import (  # noqa: E402
    client_adapters,
    controller,
    handoff_contract,
    mcp_server,
    scheduler,
    session_index,
)


class _DummyTask46Adapter:
    client_id = "task46_partner"

    def capabilities(self):
        return {
            "client_id": self.client_id,
            "available": True,
            "status": "READY",
            "real_request_status": "VERIFIED",
            "supported_roles": ["implement", "tests"],
            "supports_resume": True,
            "cost_tier": "economy",
            "adapter_stage": "TASK46_CUSTOM",
            "block_reason": None,
            "notes": {},
        }

    def health(self):
        return {"client_id": self.client_id, "available": True, "status": "READY"}

    def build_launch_spec(self, prompt: str, workdir: str, *, model=None, session_id=None, **kwargs):
        return {"ok": True, "argv": ["dummy", workdir, prompt], "reason_code": None}

    def parse_outcome(self, stdout: str, stderr: str, exit_code):
        return {"status": "COMPLETED", "exit_code": exit_code, "summary": stdout, "session_id": "t46-1", "model_observed": "dummy-1", "usage": "UNKNOWN"}

    def supports_resume(self) -> bool:
        return True


class Task45ControllerTests(unittest.TestCase):
    def test_client_capabilities_and_task46_extension(self) -> None:
        caps = client_adapters.list_client_capabilities(include_models=False)
        clients = caps["clients"]
        self.assertIn("antigravity", clients)
        self.assertIn("doubao", clients)
        self.assertIn("local", clients)
        self.assertFalse(clients["codex"]["available"])
        self.assertEqual(clients["codex"]["status"], "FORBIDDEN_POLICY")
        self.assertFalse(clients["opencode"]["available"])
        self.assertEqual(clients["opencode"]["real_request_status"], "QUOTA_BLOCKED")
        self.assertFalse(clients["workbuddy"]["available"])
        self.assertEqual(clients["workbuddy"]["real_request_status"], "MANUAL_REQUIRED")

        # Dynamic TASK46 registration
        client_adapters.register_external_adapter(_DummyTask46Adapter())
        try:
            caps2 = client_adapters.list_client_capabilities(include_models=False)["clients"]
            self.assertIn("task46_partner", caps2)
            self.assertTrue(caps2["task46_partner"]["available"])
            self.assertTrue(caps2["task46_partner"]["supports_resume"])
        finally:
            client_adapters.unregister_external_adapter("task46_partner")

        with self.assertRaises(ValueError):
            class _BadCodex(_DummyTask46Adapter):
                client_id = "codex"
            client_adapters.register_external_adapter(_BadCodex())

    def test_scheduler_critical_path_stats_and_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj_sched"
            controller.project_init(proj, "schedule test")
            # Record historical advantage for doubao on tests
            for _ in range(3):
                scheduler.record_outcome(proj, "doubao", "tests", "COMPLETED", 4.0)
                scheduler.record_outcome(proj, "antigravity", "tests", "FAILED", 40.0)

            steps = [
                {"step_id": "S1", "role": "requirements", "depends_on": []},
                {"step_id": "S2", "role": "implement", "depends_on": ["S1"]},
                {"step_id": "S3", "role": "tests", "depends_on": ["S1"]},
                {"step_id": "S4", "role": "verify", "depends_on": ["S2", "S3"]},
            ]
            health = {
                "local": {"available": True, "status": "AVAILABLE_IN_PROCESS"},
                "doubao": {"available": True, "status": "INSTALLED", "real_request_status": "VERIFIED"},
                "antigravity": {"available": True, "status": "AGY_CLI_READY", "real_request_status": "VERIFIED_CLI"},
            }
            assigned = scheduler.assign_plan(proj, steps, health, budget_left=5, respect_explicit=False)
            by_id = {d["step_id"]: d for d in assigned}
            self.assertEqual(by_id["S1"]["chosen"], "local")
            self.assertEqual(by_id["S3"]["chosen"], "doubao")
            self.assertEqual(by_id["S4"]["chosen"], "local")
            self.assertTrue(by_id["S1"]["critical"])

            # Budget=0 blocks model agents, only local stays eligible
            no_budget = scheduler.score_agent("doubao", "tests", {}, budget_left=0, health=health, critical=False)
            self.assertFalse(no_budget["eligible"])
            self.assertEqual(no_budget["reason"], "BUDGET_EXHAUSTED")

            # Leader-only role blocked from leaf delegation
            leader_check = scheduler.score_agent("antigravity", "plan", {}, budget_left=5, health=health, critical=True)
            self.assertFalse(leader_check["eligible"])
            self.assertEqual(leader_check["reason"], "leader_only")

    def test_session_index_and_no_uncertain_auto_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj_sess"
            g_idx = Path(tmp) / "global_sessions.json"
            controller.project_init(proj, "session index test")
            session_index.upsert_client_session(
                proj,
                client_id="antigravity",
                session_id="conv-agy-100",
                step_id="STEP-02",
                model="gemini-4-hydrogen-medium",
                status="COMPLETED",
                global_index_path=g_idx,
            )
            session_index.upsert_client_session(
                proj,
                client_id="doubao",
                session_id="run-db-200",
                step_id="STEP-03",
                model="UNKNOWN",
                status="UNCERTAIN",
                global_index_path=g_idx,
            )
            resumable = session_index.list_client_sessions(proj, only_resumable=True, global_index_path=g_idx)
            self.assertEqual(resumable["count"], 1)
            self.assertEqual(resumable["entries"][0]["session_id"], "conv-agy-100")

            rplan = session_index.get_resume_plan(proj, global_index_path=g_idx)
            self.assertFalse(rplan["can_auto_resume"])
            self.assertEqual(len(rplan["requires_manual_reconcile"]), 1)
            self.assertEqual(rplan["requires_manual_reconcile"][0]["step_id"], "STEP-03")

    def test_handoff_contract_compact_and_anti_recursion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj_hoff"
            controller.project_init(proj, "compact handoff")
            (proj / "inputs").mkdir(parents=True, exist_ok=True)
            (proj / "inputs" / "contract.md").write_text("# Contract\nImplement add(a,b)\n", encoding="utf-8")
            (proj / "src").mkdir(parents=True, exist_ok=True)
            (proj / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            # Simulate bulky history log so compression ratio is demonstrably < 1
            (proj / ".agenthub_personal" / "events.jsonl").write_text("x\n" * 4000, encoding="utf-8")

            step = {
                "step_id": "STEP-03",
                "role": "tests",
                "agent": "doubao",
                "title": "Write tests",
                "custom_prompt": "Write unittest for src/app.py",
                "inputs": ["src/app.py"],
                "expected_artifacts": ["tests/test_app.py"],
            }
            hoff = handoff_contract.build_worker_handoff(proj, step, max_chars=2400)
            self.assertFalse(hoff["anti_recursion"]["allow_sub_planning"])
            self.assertEqual(hoff["anti_recursion"]["planning_depth"], 1)
            self.assertLess(hoff["metrics"]["handoff_chars"], hoff["metrics"]["full_history_chars"])
            self.assertFalse(hoff["metrics"]["history_duplicated"])
            self.assertEqual(hoff["contract_ref"]["path"], "inputs/contract.md")
            prompt = handoff_contract.format_worker_prompt(hoff)
            self.assertIn("allow_sub_planning=false", prompt)

    def test_controller_end_to_end_local_cli_and_mcp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj_e2e"
            init_res = controller.project_init(proj, "build and verify local calc")
            self.assertTrue(init_res["ok"])
            (proj / "src").mkdir(parents=True, exist_ok=True)
            (proj / "src" / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
            (proj / "tests").mkdir(parents=True, exist_ok=True)
            (proj / "tests" / "test_calc.py").write_text(
                "import unittest\nfrom src.calc import add\nclass CalcTests(unittest.TestCase):\n def test_add(self): self.assertEqual(add(2, 3), 5)\n",
                encoding="utf-8")

            specs = [
                {
                    "step_id": "STEP-01",
                    "title": "Requirements",
                    "role": "requirements",
                    "agent": "local",
                    "expected_artifacts": ["inputs/requirements.json"],
                    "depends_on": [],
                },
                {
                    "step_id": "STEP-04",
                    "title": "Run local tests",
                    "role": "verify",
                    "agent": "local",
                    "expected_artifacts": [
                        "results/test_results.json",
                        "results/test_stdout.log",
                        "results/test_stderr.log",
                    ],
                    "depends_on": ["STEP-01"],
                },
            ]
            c_res = controller.task_create(proj, specs, replace=True)
            self.assertTrue(c_res["ok"])

            d_res = controller.dispatch_batch(proj, wait=True, timeout=60)
            self.assertTrue(d_res["ok"])
            self.assertTrue(d_res["wait"]["all_completed"],
                            {"dispatch": d_res, "steps": core.load_state(proj)["steps"]})

            arts = controller.artifacts(proj, step_id="STEP-04", include_content=True)
            self.assertTrue(arts["ok"])
            self.assertEqual(arts["count"], 3)
            self.assertTrue(all(a["verified"] for a in arts["artifacts"]))

            summ = controller.summarize(proj)
            self.assertTrue(summ["all_completed"])
            self.assertEqual(summ["telemetry"]["tokens"], "UNKNOWN")

            # CLI check
            cli_proc = subprocess.run(
                [sys.executable, "-X", "utf8", "-m", "personal.controller.cli", "--project", str(proj), "--json", "status"],
                cwd=str(V14_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
            )
            self.assertEqual(cli_proc.returncode, 0, cli_proc.stderr)
            cli_data = json.loads(cli_proc.stdout)
            self.assertTrue(cli_data["all_completed"])

            # MCP stdio JSON-RPC 2.0 round-trip
            mcp_cfg = mcp_server.write_project_mcp_config(proj)
            self.assertTrue(mcp_cfg.is_file())
            messages = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "agenthub_get_status", "arguments": {"project": str(proj)}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "agenthub_summarize", "arguments": {"project": str(proj)}}},
                {"jsonrpc": "2.0", "id": 6, "method": "shutdown", "params": {}},
            ]
            mcp_proc = subprocess.run(
                [sys.executable, "-u", str(V14_ROOT / "src" / "personal" / "controller" / "mcp_server.py")],
                input="\n".join(json.dumps(m) for m in messages) + "\n",
                cwd=str(V14_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
            )
            self.assertEqual(mcp_proc.returncode, 0, mcp_proc.stderr)
            responses = [json.loads(line) for line in mcp_proc.stdout.splitlines() if line.strip()]
            by_id = {r["id"]: r for r in responses}
            self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "agenthub-controller-mcp")
            tool_names = {t["name"] for t in by_id[3]["result"]["tools"]}
            self.assertIn("agenthub_dispatch_batch", tool_names)
            self.assertIn("agenthub_cancel", tool_names)
            self.assertIn("agenthub_resume", tool_names)
            self.assertFalse(by_id[4]["result"]["isError"])
            self.assertTrue(by_id[4]["result"]["structuredContent"]["all_completed"])
            self.assertTrue(by_id[5]["result"]["structuredContent"]["all_completed"])

    def test_create_from_goal_batch_dispatch_cancel_reconcile_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "proj_b1"
            p2 = Path(tmp) / "proj_b2"

            # 1. create_from_goal (natural language -> DAG + Neon/Sonnet/Local rules)
            controller.project_init(p1, "authorized offline fixture for plan construction")
            from agenthub_test_support import owner_enable_test_workers
            owner_enable_test_workers(p1, ["antigravity", "doubao"])
            cg = controller.create_from_goal(
                p1,
                "实现并重构并发状态机模块 calc.py",
                mode="balanced",
                constraints=["只用标准库"],
            )
            self.assertTrue(cg["ok"])
            self.assertGreaterEqual(len(cg["steps"]), 5)

            # 2. Multi-project batch dispatch using local steps
            for proj in (p1, p2):
                controller.project_init(proj, "batch local calc")
                controller.task_create(
                    proj,
                    [
                        {
                            "step_id": "STEP-01",
                            "title": "Req",
                            "role": "requirements",
                            "agent": "local",
                            "expected_artifacts": ["inputs/requirements.json"],
                            "depends_on": [],
                        },
                    ],
                    replace=True,
                )
                (proj / "src").mkdir(parents=True, exist_ok=True)
                (proj / "src" / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
            batch_res = controller.dispatch_projects_batch([p1, p2], max_concurrent_projects=2, wait=True, timeout=60)
            self.assertTrue(batch_res["ok"])
            self.assertEqual(batch_res["count"], 2)

            # 3. Cancel / UNCERTAIN / Reconcile / Resume safety
            st = core.load_state(p1)
            st["steps"][0]["status"] = "UNCERTAIN"
            st["steps"][0]["reason_code"] = "TEST_UNCERTAIN"
            core.save_state(p1, st)

            # Resume MUST NOT auto-replay UNCERTAIN
            res_before = controller.resume(p1, wait=True)
            self.assertIn("STEP-01", res_before["uncertain_not_replayed"])
            self.assertEqual(core.load_state(p1)["steps"][0]["status"], "UNCERTAIN")

            # Reconcile explicitly -> becomes PENDING -> Resume completes it
            rec_res = controller.reconcile(p1, "STEP-01", by="leader", reason="verified safe to rerun")
            self.assertTrue(rec_res["ok"])
            res_after = controller.resume(p1, wait=True)
            self.assertTrue(res_after["wait"]["all_completed"],
                            {"resume": res_after, "steps": core.load_state(p1)["steps"]})


if __name__ == "__main__":
    unittest.main()
