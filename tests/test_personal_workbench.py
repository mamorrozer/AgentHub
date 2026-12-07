#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""TASK39 B/C 组：路由、遥测、模板与多项目工作台单元测试。"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from personal import core, routing, telemetry, templates, workbench
import agenthub_data_root


class RoutingTests(unittest.TestCase):
    def test_policy_routes(self):
        simple = routing.recommend({"task_type": "simple_implementation"})
        self.assertEqual(simple["agent"], "antigravity")
        self.assertIn("hydrogen", simple["model"])
        complex_ = routing.recommend({"task_type": "complex_implementation"})
        self.assertEqual(complex_["agent"], "antigravity")
        self.assertIn("neon", complex_["model"])
        doc = routing.recommend({"task_type": "document_work"})
        self.assertEqual(doc["agent"], "doubao")
        self.assertEqual(doc["model"], "UNKNOWN")
        local = routing.recommend({"task_type": "deterministic"})
        self.assertEqual(local["agent"], "local")
        self.assertEqual(local["price"], "UNKNOWN")
        self.assertFalse(local["paid_overage_allowed"])

    def test_code_review_prefers_claude_or_falls_back(self):
        rec = routing.recommend({"task_type": "code_review"})
        self.assertEqual(rec["agent"], "antigravity")
        self.assertTrue(
            "claude-sonnet" in rec["model"] or "neon" in rec["model"],
            "review should use Claude Sonnet when observed, otherwise Neon fallback")
        # A clean distribution ships no probe evidence; UNKNOWN is the honest
        # state until the client is actually observed. Never assert an online
        # observation that this machine did not make.
        self.assertIn(rec["model_availability"], ("OBSERVED_AVAILABLE", "UNKNOWN"))

    def test_opus_is_opt_in_only(self):
        rec = routing.recommend({"task_type": "simple_implementation", "model": "claude-opus-5-5-high"})
        self.assertTrue(rec["premium_opt_in"])
        self.assertEqual(rec["selection_source"], "explicit_premium_model")
        auto = routing.recommend({"task_type": "simple_implementation"})
        self.assertFalse(auto["premium_opt_in"])


class TelemetryTests(unittest.TestCase):
    def test_step_and_project_tokens(self):
        step = {"step_id": "STEP-02", "agent": "antigravity", "attempt": 2}
        result = {"reason_code": "RESULT_READY",
                  "antigravity_verification": {"model_requested": "gemini-4-hydrogen-medium",
                                               "model_observed": "gemini-4-hydrogen-medium",
                                               "usage": {"input_tokens": 100, "output_tokens": 20,
                                                         "total_tokens": 120}}}
        metrics = telemetry.step_metrics(step, result, started_at="2026-12-01T00:00:00+00:00",
                                         finished_at="2026-12-01T00:00:10+00:00")
        self.assertEqual(metrics["model_requests"], 2)
        self.assertEqual(metrics["duration_seconds"], 10.0)
        self.assertEqual(metrics["tokens"]["total_tokens"], 120)
        state = {"steps": [{"step_id": "STEP-02", "agent": "antigravity",
                           "metrics": metrics}]}
        snap = telemetry.project_snapshot(state)
        self.assertEqual(snap["tokens"]["total_tokens"], 120)
        self.assertEqual(snap["model_requests"], 2)
        self.assertEqual(snap["price"], "UNKNOWN")

    def test_unknown_tokens_stay_unknown(self):
        metrics = telemetry.step_metrics({"agent": "doubao", "attempt": 1},
                                         {"reason_code": "RESULT_READY"},
                                         started_at=None, finished_at=None)
        self.assertEqual(metrics["tokens"], "UNKNOWN")
        snap = telemetry.project_snapshot({"steps": [{"metrics": metrics}]})
        self.assertEqual(snap["tokens"], "UNKNOWN")


class TemplateTests(unittest.TestCase):
    def test_five_templates_are_complete(self):
        listing = templates.list_templates()
        self.assertEqual(len(listing["templates"]), 5)
        for item in listing["templates"]:
            got = templates.get_template(item["template_id"])
            self.assertGreaterEqual(len(got["stages"]), 4)
            self.assertTrue(all(s["expected_artifacts"] for s in got["stages"]))
            self.assertTrue(all(a.startswith("inputs/") or "/" in a for s in got["stages"]
                                for a in s["expected_artifacts"]))

    def test_template_applies_without_prebuilt_artifacts(self):
        agenthub_data_root.reset_entries()
        tmp = Path(tempfile.mkdtemp(prefix="ah_tpl_"))
        try:
            core.project_init(tmp, "测试模板：实现一个小模块")
            from agenthub_test_support import owner_enable_test_workers
            owner_enable_test_workers(tmp, ["antigravity", "doubao"])
            # apply_template resolves through the identity registry, which
            # refuses unregistered paths; fixtures must register like a real
            # project import does.
            workbench.register_project(tmp, tmp.name, "测试模板：实现一个小模块", None)
            result = workbench.apply_template(tmp, "02_python_general_dev")
            self.assertEqual(result["status"], "CONFIGURED")
            state = core.load_state(tmp)
            self.assertEqual(len(state["steps"]), 6)
            self.assertEqual(state["steps"][1]["agent"], "antigravity")
            self.assertIn("hydrogen", state["steps"][1]["model"])
            for step in state["steps"]:
                self.assertEqual(step["status"], "PENDING")
                self.assertEqual(step["artifacts"], [])
                for rel in step["expected_artifacts"]:
                    self.assertFalse((tmp / rel).exists(), "模板不得预置产物: %s" % rel)
            self.assertTrue((tmp / "inputs" / "contract.md").is_file())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class WorkbenchTests(unittest.TestCase):
    def test_project_list_is_curated_and_chinese(self):
        agenthub_data_root.reset_entries()
        tmp = Path(tempfile.mkdtemp(prefix="ah_wb_list_"))
        old_env = os.environ.get("AGENTHUB_DATA_DIR")
        old_test_root = os.environ.get("AGENTHUB_TEST_DATA_ROOT")
        old = (workbench.PANEL_STATE, workbench.REGISTRY_PATH,
               workbench.PROCESS_PATH)
        try:
            agenthub_data_root.reset_entries()
            if os.environ.get("AGENTHUB_DATA_ROOT_MODE", "").strip().lower() == "test":
                os.environ["AGENTHUB_TEST_DATA_ROOT"] = str(tmp)
            else:
                os.environ["AGENTHUB_DATA_DIR"] = str(tmp)
            workbench.PANEL_STATE = tmp / "panel" / "state"
            workbench.REGISTRY_PATH = workbench.PANEL_STATE / "projects.json"
            workbench.PROCESS_PATH = workbench.PANEL_STATE / "processes.json"
            sample = tmp / "projects" / "sample"
            core.project_init(sample, "合成示例项目")
            workbench.REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
            workbench.REGISTRY_PATH.write_text(json.dumps({
                "schema": "agenthub.panel.projects/1",
                "projects": [{"path": "projects/sample",
                              "display_name": "示例：合成项目",
                              "goal": "合成测试数据",
                              "template_id": "02_python_general_dev"}],
            }, ensure_ascii=False), encoding="utf-8")
            listing = workbench.list_projects()
            names = [p["display_name"] for p in listing["projects"]]
            self.assertTrue(any(n.startswith("示例：") for n in names), names)
            self.assertNotIn("smoke_project", names)
        finally:
            (workbench.PANEL_STATE, workbench.REGISTRY_PATH,
             workbench.PROCESS_PATH) = old
            if old_env is None:
                os.environ.pop("AGENTHUB_DATA_DIR", None)
            else:
                os.environ["AGENTHUB_DATA_DIR"] = old_env
            if old_test_root is None:
                os.environ.pop("AGENTHUB_TEST_DATA_ROOT", None)
            else:
                os.environ["AGENTHUB_TEST_DATA_ROOT"] = old_test_root
            agenthub_data_root.reset_entries()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_create_project_registers_and_applies_template(self):
        agenthub_data_root.reset_entries()
        tmp = Path(tempfile.mkdtemp(prefix="ah_wb_"))
        old = (workbench.WORKSPACE, workbench.PANEL_STATE,
               workbench.REGISTRY_PATH, workbench.PROCESS_PATH)
        try:
            workbench.WORKSPACE = tmp
            workbench.PANEL_STATE = tmp / "state"
            workbench.REGISTRY_PATH = tmp / "state" / "projects.json"
            workbench.PROCESS_PATH = tmp / "state" / "processes.json"
            folder = "cn_demo_%d" % os.getpid()
            from agenthub_test_support import owner_enable_test_workers
            original_apply = workbench.apply_template
            def authorized_apply(project, template_id):
                owner_enable_test_workers(project, ["antigravity", "doubao"])
                return original_apply(project, template_id)
            workbench.apply_template = authorized_apply
            try:
                result = workbench.create_project("中文测试项目", "实现一个可测试的小功能",
                                                  "02_python_general_dev", folder)
            finally:
                workbench.apply_template = original_apply
            self.assertEqual(result["path"], "projects/" + folder)
            listing = workbench.list_projects()
            self.assertTrue(any(p["display_name"] == "中文测试项目" and p["template_id"]
                                for p in listing["projects"]))
            view = workbench.view(result["path"])
            self.assertEqual(view["counts"]["total"], 6)
            self.assertEqual(view["counts"]["completed"], 0)
            self.assertEqual(view["telemetry"]["price"], "UNKNOWN")
        finally:
            (workbench.WORKSPACE, workbench.PANEL_STATE,
             workbench.REGISTRY_PATH, workbench.PROCESS_PATH) = old
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
