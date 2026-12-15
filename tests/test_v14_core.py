#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""TASK43 / AgentHub V1.4：模式、规划、记忆、会话、对话、首页、导入与修复策略的离线集成测试。

这些测试不调用任何真实模型：
  * 真实执行路径由 tests/test_v14_panel.py 之外的端到端记录（run 日志）负责；
  * 这里只验证 V1.4 增量层的确定性行为与失败语义（不把 UNKNOWN 当成功）。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest

import agenthub_data_root  # noqa: E402
from pathlib import Path
from unittest import mock

from personal import core, workbench
from personal.v14 import adaptive, conversation, dashboard, memory, modes, planner, projects, sessions


def _tmp_project(goal="写一个纯本地脚本 app.py，只用标准库"):
    agenthub_data_root.reset_entries()
    root = Path(tempfile.mkdtemp(prefix="v14test_"))
    core.project_init(root, goal)
    # The panel/workbench resolves projects through the identity registry and
    # refuses unregistered paths by design, so a fixture must register itself
    # the same way a real import would (register_project is idempotent per path).
    try:
        from personal import workbench
        workbench.register_project(root, root.name, goal, None)
    except ImportError:  # pragma: no cover - identity registry always ships
        pass
    return root


class ModesTests(unittest.TestCase):
    def test_three_modes_have_visible_limits(self):
        doc = modes.describe()
        ids = [m["mode"] for m in doc["modes"]]
        self.assertEqual(ids, ["fast", "balanced", "deep"])
        self.assertEqual(doc["default_mode"], "balanced")
        for item in doc["modes"]:
            self.assertGreater(item["budget"], 0)
            self.assertGreaterEqual(item["max_parallel"], 1)
            self.assertGreaterEqual(item["max_repair_rounds"], 0)
            self.assertTrue(item["allowed_models"])
            self.assertIn("*opus*", item["denied_models"])

    def test_model_policy_denies_premium_and_fast_denies_claude(self):
        self.assertFalse(modes.model_allowed("balanced", "claude-opus-5-5-high"))
        self.assertTrue(modes.model_allowed("balanced", "claude-sonnet-5-5-medium"))
        self.assertFalse(modes.model_allowed("fast", "claude-sonnet-5-5-medium"))
        self.assertFalse(modes.model_allowed("fast", "gemini-4-neon-high"))
        self.assertTrue(modes.model_allowed("deep", "gemini-4-neon-high"))
        self.assertTrue(modes.model_allowed("balanced", "UNKNOWN"))

    def test_apply_to_state_writes_budget_and_config(self):
        root = _tmp_project()
        try:
            state = core.load_state(root)
            changed = modes.apply_to_state(state, "deep")
            self.assertEqual(changed["mode"], "deep")
            self.assertEqual(state["config"]["parallel"], 3)
            self.assertEqual(state["config"]["timeout_seconds"], 240)
            self.assertEqual(state["budget"]["max"], 16)
            self.assertEqual(state["v14"]["limits"]["max_repair_rounds"], 4)
            core.save_state(root, state)
            reloaded = core.load_state(root)
            self.assertEqual(modes.state_mode(reloaded), "deep")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_old_project_defaults_to_balanced(self):
        self.assertEqual(modes.state_mode({"steps": []}), "balanced")
        self.assertEqual(modes.state_mode({"v14": {"mode": "weird"}}), "balanced")

    def test_check_steps_reports_without_rewriting(self):
        steps = [{"step_id": "STEP-02", "agent": "antigravity", "model": "claude-opus-5-5-high"}]
        result = modes.check_steps("balanced", steps)
        self.assertFalse(result["ok"])
        self.assertEqual(result["violations"][0]["field"], "model")
        self.assertEqual(steps[0]["model"], "claude-opus-5-5-high",
                         "显式模型不能被静默改写")


class PlannerTests(unittest.TestCase):
    def test_parse_goal_splits_constraints_and_module(self):
        parsed = planner.parse_goal(
            "实现 report.py，汇总 CSV 到 results/summary.json。约束：只用标准库，不联网")
        self.assertIn("report", parsed["module"])
        self.assertIn("只用标准库", " ".join(parsed["constraints"]))
        self.assertNotIn("约束", parsed["goal"])

    def test_validate_steps_rejects_cycle_and_absolute_path(self):
        absolute = [{"step_id": "A", "title": "a", "role": "implement", "agent": "local",
                    "expected_artifacts": ["/etc/passwd"], "depends_on": []}]
        check = planner.validate_steps(absolute)
        self.assertFalse(check["ok"])
        self.assertIn("相对", " ".join(check["problems"]))

        cycle = [
            {"step_id": "B", "title": "b", "role": "implement", "agent": "local",
             "expected_artifacts": ["results/b.txt"], "depends_on": ["C"]},
            {"step_id": "C", "title": "c", "role": "implement", "agent": "local",
             "expected_artifacts": ["results/c.txt"], "depends_on": ["B"]},
        ]
        check = planner.validate_steps(cycle)
        self.assertFalse(check["ok"])
        self.assertIn("环", " ".join(check["problems"]))

        good = [{"step_id": "STEP-01", "title": "a", "role": "requirements", "agent": "local",
                 "expected_artifacts": ["inputs/requirements.json"], "depends_on": []}]
        self.assertTrue(planner.validate_steps(good)["ok"])

    def test_new_project_uses_local_planner_and_keeps_goal_artifacts(self):
        root = _tmp_project()
        try:
            plan = planner.plan("实现 journal_stats.py，输出 results/monthly.json。约束：只用标准库",
                                mode="balanced", project=root)
            self.assertEqual(plan["source"], "LOCAL_PLANNER")
            steps = {s["step_id"]: s for s in plan["steps"]}
            self.assertIn("src/journal_stats.py", steps["STEP-02"]["expected_artifacts"])
            self.assertEqual(steps["STEP-02"]["agent"], "antigravity")
            self.assertEqual(steps["STEP-03"]["agent"], "doubao")
            self.assertIn("STEP-05B", steps)
            self.assertNotIn("claude-opus", json.dumps(plan))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_fast_mode_has_no_independent_review(self):
        root = _tmp_project()
        try:
            plan = planner.plan("实现 app.py，输出 results/out.json", mode="fast", project=root)
            roles = [s["step_id"] for s in plan["steps"]]
            self.assertNotIn("STEP-05B", roles)
            self.assertNotIn("antigravity", json.dumps([s.get("agent") for s in plan["steps"]]))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_code_project_hands_over_to_task40(self):
        root = _tmp_project()
        try:
            (root / "src").mkdir(exist_ok=True)
            (root / "src" / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
            (root / "src" / "b.py").write_text("def b():\n    return 2\n", encoding="utf-8")
            os.environ["AGENTHUB_PLANNER_AI"] = "off"  # 本用例只验桥接与回退标注，不发真实模型请求
            try:
                plan = planner.plan("给现有工程补一个 CSV 导出与测试", mode="balanced", project=root)
            finally:
                os.environ.pop("AGENTHUB_PLANNER_AI", None)
            # AI Planner 不可用/被禁用时，必须显式标成启发式回退，而不是悄悄当成 TASK40 成功。
            self.assertIn(plan["source"], ("AI_PLANNER", "HEURISTIC_FALLBACK", "TASK40_PLANNER",
                                           "TASK40_PLANNER_COMPAT"))
            self.assertTrue(plan["steps"])
            for step in plan["steps"]:
                self.assertIn("budget", step)
                self.assertIn("timeout_seconds", step)
                self.assertIn("acceptance_criteria", step)
                self.assertTrue(step["acceptance_criteria"])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_summarize_for_user_labels_local_and_doubao(self):
        plan = {"mode": "balanced", "steps": [
            {"step_id": "STEP-01", "title": "需求", "role": "requirements", "agent": "local"},
            {"step_id": "STEP-03", "title": "测试", "role": "tests", "agent": "doubao"},
            {"step_id": "STEP-02", "title": "实现", "role": "implement", "agent": "antigravity",
             "model": "gemini-4-hydrogen-medium"},
        ]}
        doc = planner.summarize_for_user(plan)
        labels = {s["step_id"]: s["model"] for s in doc["steps"]}
        self.assertEqual(labels["STEP-01"], "Local 确定性")
        self.assertEqual(labels["STEP-03"], "豆包客户端默认")
        self.assertEqual(labels["STEP-02"], "gemini-4-hydrogen-medium")


class MemoryTests(unittest.TestCase):
    def test_remember_recall_dedupe_and_forget(self):
        root = _tmp_project()
        try:
            memory.remember(root, "goal", "做一个字符串工具")
            memory.remember(root, "goal", "做一个字符串工具")
            memory.remember(root, "lesson", "失败：测试期望写错")
            doc = memory.recall(root, "字符串", limit=10)
            goal_rec = [r for r in doc["records"] if r["kind"] == "goal"][0]
            self.assertEqual(goal_rec["hits"], 2, "同一条记忆应按 sha 去重并累计命中次数")
            self.assertEqual(memory.summary(root)["count"], 2)
            hit = memory.recall(root, "测试 期望", limit=5)["records"]
            self.assertTrue(hit and hit[0]["kind"] == "lesson")
            removed = memory.forget(root, goal_rec["id"])
            self.assertEqual(removed.get("deleted"), 1)
            self.assertEqual(memory.summary(root)["count"], 1)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class SessionTests(unittest.TestCase):
    def test_create_append_and_resume(self):
        root = _tmp_project()
        try:
            session = sessions.create(root, "首轮", "balanced")
            sessions.append(root, session["id"], "user", "做一个工具")
            sessions.append(root, session["id"], "agent", "已生成计划")
            loaded = sessions.load(root, session["id"])
            self.assertEqual(len(loaded["messages"]), 2)
            self.assertEqual(sessions.latest(root)["id"], session["id"])
            resume = sessions.resume(root)
            self.assertTrue(resume["can_resume"])
            self.assertEqual(resume["state"]["steps"], 6,
                             "project_init 默认生成 6 步骨架，恢复摘要要如实反映")
            listing = sessions.list_sessions(root)
            self.assertEqual(listing["sessions"][0]["message_count"], 2)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class ConversationTests(unittest.TestCase):
    def test_chat_revise_apply_discard_on_existing_project(self):
        root = _tmp_project()
        try:
            chat = conversation.chat(project=root, text="实现工具.py，把输入去重后写到 results/out.json。约束：只用标准库",
                                     mode="balanced")
            from agenthub_test_support import owner_enable_test_workers
            owner_enable_test_workers(root, ["antigravity", "doubao"])
            self.assertFalse(chat["created"], "传入已初始化工程时不应再新建")
            draft = chat["draft"]
            self.assertTrue(draft["steps"])
            self.assertTrue(conversation.draft_path(root).is_file())

            revised = conversation.revise(root, "改成深度模式", chat["session_id"])
            self.assertEqual(revised["mode"], "deep")
            self.assertTrue(any("深度" in c for c in revised["changes"]))

            applied = conversation.apply(root, chat["session_id"], "deep")
            state = core.load_state(root)
            self.assertEqual([s["step_id"] for s in state["steps"]], applied["steps"])
            self.assertEqual(modes.state_mode(state), "deep")
            self.assertTrue(applied["review_required"])
            self.assertLessEqual(state["budget"]["max"], 16)

            conversation.discard(root)
            self.assertFalse(conversation.draft_path(root).exists())
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_apply_is_refused_while_running(self):
        root = _tmp_project()
        try:
            chat = conversation.chat(project=root, text="实现工具.py，输出 results/out.json")
            state = core.load_state(root)
            state["steps"] = [{"step_id": "STEP-01", "title": "x", "status": "RUNNING",
                               "role": "implement", "agent": "local"}]
            core.save_state(root, state)
            with self.assertRaises(ValueError):
                conversation.apply(root, chat["session_id"])
        finally:
            shutil.rmtree(root, ignore_errors=True)


class DashboardTests(unittest.TestCase):
    def test_home_has_seven_sections_and_no_fake_quota(self):
        root = _tmp_project()
        try:
            conversation.chat(project=root, text="实现工具.py，输出 results/out.json。约束：不联网")
            home = dashboard.home(root)
            for key in ("goal", "mode", "counts", "progress", "running", "division",
                        "errors", "artifacts", "next", "quota", "stats", "plan", "memory", "sessions"):
                self.assertIn(key, home)
            self.assertEqual(home["quota"]["quota"], "UNKNOWN")
            self.assertEqual(home["quota"]["price"], "UNKNOWN")
            self.assertFalse(home["quota"]["paid_overage_enabled"])
            self.assertIn("APPLY_PLAN", [a["kind"] for a in home["next"]])
            self.assertIsInstance(home["progress"]["percent"], float)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_home_rejects_uninitialised_path(self):
        agenthub_data_root.reset_entries()
        tmp = Path(tempfile.mkdtemp(prefix="v14missing_"))
        try:
            with self.assertRaises(FileNotFoundError):
                dashboard.home(tmp)
            self.assertFalse((tmp / ".agenthub_personal").exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_unrepairable_error_is_marked_manual(self):
        root = _tmp_project()
        try:
            state = core.load_state(root)
            state["steps"] = [{"step_id": "STEP-02", "title": "实现", "role": "implement",
                               "agent": "antigravity", "status": "FAILED",
                               "reason_code": "LAUNCH_BUDGET_EXHAUSTED", "error": "预算用尽"}]
            core.save_state(root, state)
            home = dashboard.home(root)
            self.assertEqual(len(home["errors"]), 1)
            self.assertFalse(home["errors"][0]["repairable"])
            self.assertIn("MANUAL_FIX", [a["kind"] for a in home["next"]])
        finally:
            shutil.rmtree(root, ignore_errors=True)


class AdaptivePolicyTests(unittest.TestCase):
    def test_fast_mode_never_upgrades_to_antigravity(self):
        step = {"step_id": "STEP-02", "agent": "antigravity", "model": "gemini-4-hydrogen-medium",
                "reason_code": "ARTIFACT_MISSING"}
        target = adaptive._repair_target(step, "fast")
        self.assertEqual(target["agent"], "doubao")

    def test_balanced_upgrades_antigravity_but_not_opus(self):
        step = {"step_id": "STEP-05B", "agent": "antigravity", "model": "claude-sonnet-5-5-medium",
                "reason_code": "REVIEW_REJECTED"}
        target = adaptive._repair_target(step, "balanced")
        self.assertEqual(target["agent"], "antigravity")
        self.assertIn("high", target["model"] or "")
        self.assertNotIn("opus", (target["model"] or "").lower())

    def test_repair_prompt_carries_evidence_and_lesson(self):
        root = _tmp_project()
        try:
            memory.remember(root, "lesson", "上次失败：测试期望写错导致误判")
            state = core.load_state(root)
            state["steps"] = [{"step_id": "STEP-02", "title": "实现", "role": "implement",
                               "agent": "antigravity", "status": "FAILED",
                               "reason_code": "TESTS_FAILED", "error": "assert 3 != 4",
                               "attempt": 1, "expected_artifacts": ["results/out.json"]}]
            core.save_state(root, state)
            prompt = adaptive.build_repair_prompt(root, state["steps"][0], "balanced")
            self.assertIn("assert 3 != 4", prompt)
            self.assertIn("results/out.json", prompt)
            self.assertIn("上次失败", prompt)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_no_auto_replay_reasons(self):
        self.assertIn("LAUNCH_BUDGET_EXHAUSTED", adaptive.NO_AUTO_REPLAY_REASONS)
        self.assertIn("BRIDGE_ERROR", adaptive.NO_AUTO_REPLAY_REASONS)


class ImportTests(unittest.TestCase):
    def setUp(self):
        agenthub_data_root.reset_entries()
        self.tmp = Path(tempfile.mkdtemp(prefix="v14import_"))
        self.registry = self.tmp / "projects.json"
        self.processes = self.tmp / "processes.json"
        self.parallel = self.tmp / "parallel.json"
        self.patches = [
            mock.patch.object(workbench, "REGISTRY_PATH", self.registry),
            mock.patch.object(workbench, "PROCESS_PATH", self.processes),
            mock.patch.object(projects, "PARALLEL_PATH", self.parallel),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_source(self):
        src = self.tmp / "external"
        (src / "src").mkdir(parents=True)
        (src / "tests").mkdir(parents=True)
        (src / "README.md").write_text("# strkit\n\n一个小型字符串工具库\n", encoding="utf-8")
        (src / "src" / "strkit.py").write_text("def up(s):\n    return s.upper()\n", encoding="utf-8")
        (src / "tests" / "test_strkit.py").write_text(
            "import unittest\n\nclass T(unittest.TestCase):\n    def test_up(self):\n        self.assertEqual(1, 1)\n",
            encoding="utf-8")
        return src

    def test_import_copy_leaves_source_untouched(self):
        src = self._make_source()
        before = sorted(p.name for p in src.rglob("*"))
        info = projects.import_external(src, display_name="导入样例", mode="copy")
        self.assertEqual(info["mode"], "copy")
        target = Path(info["abs_path"])
        self.assertTrue((target / "inputs" / "import_manifest.json").is_file())
        self.assertTrue((target / ".agenthub_personal" / "state.json").is_file())
        self.assertEqual(sorted(p.name for p in src.rglob("*")), before,
                         "copy 模式不得改动原目录")
        self.assertFalse((src / ".agenthub_personal").exists())
        self.assertGreater(info["scan"]["files"], 0)

    def test_import_link_writes_into_source_but_keeps_files(self):
        src = self._make_source()
        info = projects.import_external(src, display_name="就地导入", mode="link")
        self.assertTrue((src / ".agenthub_personal" / "state.json").is_file())
        self.assertTrue((src / "src" / "strkit.py").is_file())
        self.assertEqual(Path(info["abs_path"]).resolve(), src.resolve())

    def test_parallel_limit_is_bounded(self):
        self.assertEqual(projects.set_concurrency(9)["max_concurrent_projects"], 4)
        self.assertEqual(projects.set_concurrency(0)["max_concurrent_projects"], 1)
        state = projects.parallel_state()
        self.assertIn("running", state)
        self.assertTrue(state["can_start_more"])


class V14FixRegressionTests(unittest.TestCase):
    """真实运行中暴露的两个缺陷的回归：换执行者丢模型、launch fact 120s 过期。"""

    def test_revise_to_antigravity_keeps_valid_model(self):
        root = _tmp_project()
        chat = conversation.chat(project=str(root), text="写一个统计脚本，输出 results/sum.json",
                                 mode="deep")
        conversation.revise(chat["project"], "测试改用 Antigravity",
                            session_id=chat["session_id"])
        draft = conversation.load_draft(chat["project"])
        tests_step = [s for s in draft["steps"] if s.get("role") == "tests"][0]
        self.assertEqual(tests_step["agent"], "antigravity")
        self.assertTrue(tests_step["model"], "换回 Antigravity 必须带合法模型，否则 MODEL_INVALID")
        self.assertTrue(modes.model_allowed(draft["mode"], tests_step["model"]))
        self.assertFalse(modes.check_steps(draft["mode"], draft["steps"])["violations"])

    def test_fact_ttl_is_configurable(self):
        import subprocess
        import sys
        vendor = str(Path(__file__).resolve().parents[1] / "adapters" / "client_integration" /
                     "vendor" / "task27_src")
        code = "from launch_broker import facts; print(facts.FACT_TTL_SECONDS)"
        base_env = dict(os.environ, PYTHONPATH=vendor)
        for value, expected in (("1800", "1800"), (None, "120")):
            env = dict(base_env)
            env.pop("AGENTHUB_FACT_TTL_SECONDS", None)
            if value:
                env["AGENTHUB_FACT_TTL_SECONDS"] = value
            out = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", code],
                                 capture_output=True, text=True, env=env, cwd=str(Path(__file__).resolve().parents[1]))
            self.assertEqual(out.stdout.strip(), expected, out.stderr[-400:])


if __name__ == "__main__":
    unittest.main(verbosity=2)
