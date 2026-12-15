# -*- coding: utf-8 -*-
"""Offline unit tests for the 5 reusable templates, workflows, configs, and project MCP bridge."""
from __future__ import annotations

import ast
import json
import subprocess
import sys
import unittest
from pathlib import Path

import _test_support  # noqa: F401

from antigravity_worker.workflows import (
    build_bug_repro_tasks,
    build_embedded_ai_tasks,
    build_embedded_testing_tasks,
    build_workflow_tasks,
    make_artifact_ref,
)

ROOT = _test_support.ROOT


class TestTemplatesAndMcp(unittest.TestCase):
    TEMPLATE_DIRS = (
        "01_embedded_software_testing",
        "02_python_general_dev",
        "03_bug_repro_regression",
        "04_code_review_repair",
        "05_embedded_ai_projects",
    )

    def test_all_five_templates_complete_and_valid(self):
        for name in self.TEMPLATE_DIRS:
            tdir = ROOT / "templates" / name
            with self.subTest(template=name):
                tpl = json.loads((tdir / "template.json").read_text(encoding="utf-8"))
                self.assertFalse(tpl["paid_overage_enabled"])
                self.assertEqual(tpl["context_discipline"]["handoff_mode"], "artifact_ref")
                skill_text = (tdir / "SKILL.md").read_text(encoding="utf-8")
                self.assertTrue(skill_text.startswith("---\nname: "))
                wf_meta = json.loads((tdir / "workflow.json").read_text(encoding="utf-8"))
                self.assertIn("args", wf_meta)
                wf_src = (tdir / "workflow.py").read_text(encoding="utf-8")
                # Wrap in async def so top-level await in run_workflow parses cleanly under ast.parse
                indented = "\n".join("    " + line for line in wf_src.splitlines())
                ast.parse("async def _wf():\n" + indented + "\n")

        for swarm_dir in ("01_embedded_software_testing", "04_code_review_repair", "05_embedded_ai_projects"):
            self.assertTrue((ROOT / "templates" / swarm_dir / "swarm_brief.md").is_file())

    def test_workflow_task_builders_and_artifact_ref(self):
        cfg_path = ROOT / "configs" / "model_routing.json"
        ref = make_artifact_ref(cfg_path, "routing config", role="config")
        self.assertEqual(ref["schema"], "agenthub.artifact-ref/1")
        self.assertEqual(len(ref["sha256"]), 64)

        emb = build_embedded_testing_tasks(run_id="R1", target_mcu="STM32F407", source_files=["dma.c"])
        self.assertEqual(len(emb), 2)
        self.assertEqual(emb[0]["routing_profile"], "testing_and_repair")
        self.assertEqual(emb[1]["routing_profile"], "independent_review")

        repro = build_bug_repro_tasks(run_id="R2", bug_summary="off-by-one", target_module="ring.py")
        self.assertEqual(len(repro), 2)

        emb_ai = build_embedded_ai_tasks(run_id="R3", model_spec="int8 keyword spotter")
        self.assertEqual(len(emb_ai), 2)
        self.assertEqual(emb_ai[0]["routing_profile"], "complex_coding")

        py_wf = build_workflow_tasks(run_id="R4", specification="build parser")
        self.assertEqual([t["role"] for t in py_wf], ["implement", "test", "review"])

    def test_configs_consistent_and_no_paid_overages(self):
        agy_cfg = json.loads((ROOT / "configs" / "antigravity.json").read_text(encoding="utf-8"))
        route_cfg = json.loads((ROOT / "configs" / "model_routing.json").read_text(encoding="utf-8"))
        self.assertFalse(agy_cfg["paid_overage_enabled"])
        self.assertFalse(route_cfg["paid_overage_enabled"])
        self.assertFalse(agy_cfg["clients"]["codex"]["enabled"])
        self.assertTrue(agy_cfg["clients"]["antigravity-cli"]["enabled"])

    def test_project_mcp_bridge_stdio_handshake(self):
        bridge = ROOT / "mcp_verify_workspace" / "agenthub_mcp_bridge.py"
        sandbox = ROOT / "mcp_verify_workspace" / "sandbox"
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ping", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "read_text", "arguments": {"path": "../secret.txt"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "shutdown", "params": {}},
        ]
        proc = subprocess.run(
            [sys.executable, "-u", str(bridge), "--root", str(sandbox)],
            input=("\n".join(json.dumps(r) for r in reqs) + "\n").encode("utf-8"),
            capture_output=True, text=False, timeout=10,
        )
        self.assertEqual(proc.returncode, 0)
        stderr = proc.stderr.decode("utf-8", errors="replace")
        self.assertIsNotNone(proc.stdout, stderr)
        stdout = proc.stdout.decode("utf-8", errors="replace")
        resps = [json.loads(line) for line in stdout.splitlines() if line.strip()]
        self.assertEqual(len(resps), 5)  # notification silently ignored
        self.assertEqual(resps[2]["result"]["content"][0]["text"], "pong")
        self.assertTrue(resps[3]["result"]["isError"])  # path traversal rejected


if __name__ == "__main__":
    unittest.main()
