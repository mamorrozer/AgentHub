# -*- coding: utf-8 -*-
"""P03 使用层：只验证会真正影响“日常使用”的行为。

覆盖：
  1 版本与数据目录来自事实（VERSION.json），不是目录名；
  2 首页总览契约：四个工作流入口、开始清单、横幅；
  3 低成本开关：只动 enabled，其它键保留，写前备份；
  4 远程草稿：只读账本、只统计待审批，不提供批准动作；
  5 任务报告：失败原因 → 可执行修复，产物存在性/摘要；
  6 审批/预算动作被拒绝（防 UI 变成绕过入口）；
  7 doctor 在合并快照上无 FAIL；
  8 更新保护清单存在且可比较。
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agenthub_ux import (cost, doctor, identity, lifecycle, panel_api,  # noqa: E402
                         paths, projects, remote, report, update, views, workflows)
import agenthub_data_root  # noqa: E402


class TempData(unittest.TestCase):
    def setUp(self):
        # AD05: each case binds its own temporary data root, so the per-process
        # entry cache must be cleared first (test hook, not a product change).
        agenthub_data_root.reset_entries()
        self._old = os.environ.get("AGENTHUB_DATA_DIR")
        self._old_n02 = os.environ.get("AGENTHUB_N02_CONFIG")
        self._old_test_root = os.environ.get("AGENTHUB_TEST_DATA_ROOT")
        agenthub_data_root.reset_entries()
        self.tmp = tempfile.TemporaryDirectory()
        if os.environ.get("AGENTHUB_DATA_ROOT_MODE", "").strip().lower() == "test":
            os.environ["AGENTHUB_TEST_DATA_ROOT"] = self.tmp.name
        else:
            os.environ["AGENTHUB_DATA_DIR"] = self.tmp.name
        os.environ.pop("L05_DATA_DIR", None)

    def tearDown(self):
        if self._old is not None:
            os.environ["AGENTHUB_DATA_DIR"] = self._old
        else:
            os.environ.pop("AGENTHUB_DATA_DIR", None)
        if self._old_n02 is not None:
            os.environ["AGENTHUB_N02_CONFIG"] = self._old_n02
        else:
            os.environ.pop("AGENTHUB_N02_CONFIG", None)
        if self._old_test_root is not None:
            os.environ["AGENTHUB_TEST_DATA_ROOT"] = self._old_test_root
        else:
            os.environ.pop("AGENTHUB_TEST_DATA_ROOT", None)
        agenthub_data_root.reset_entries()
        self.tmp.cleanup()

    def make_project(self, name="demo", steps=None, goal="合成目标"):
        root = Path(self.tmp.name) / "projects" / name
        (root / ".agenthub_personal").mkdir(parents=True)
        state = {"schema": "agenthub.personal.state/1", "goal": goal,
                 "mode": "L0", "steps": steps or [], "updated_at": "2026-12-03T10:00:00+08:00"}
        (root / ".agenthub_personal" / "state.json").write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8")
        return root


class TestIdentity(TempData):
    def test_version_comes_from_manifest(self):
        doc = identity.identity()
        self.assertEqual(doc["identity_state"], "STRONG")
        self.assertTrue(doc["manifest_present"])
        self.assertEqual(doc["data_root"], str(Path(self.tmp.name).resolve()))
        self.assertIn("build_id", doc)

    def test_overview_contract(self):
        doc = views.overview()
        for key in ("identity", "runtime", "projects", "clients", "remote",
                    "workflows", "cost", "workspace", "task", "update", "banners",
                    "start_here"):
            self.assertIn(key, doc)
        self.assertEqual(doc["workflows"]["count"], 4)
        ids = [i["template"] for i in doc["workflows"]["items"]]
        self.assertEqual(ids, ["A_quick_fix", "B_parallel_dev",
                               "C_software_testing", "D_release"])
        self.assertGreaterEqual(len(doc["start_here"]), 4)
        self.assertIsInstance(doc["banners"], list)


class TestCost(TempData):
    def _config(self, enabled=True):
        path = Path(self.tmp.name) / "cost_mode.json"
        doc = {"schema": "agenthub.cost_mode/1", "enabled": enabled, "mode": "low_cost",
               "roles": {"fix": {"preferred": "local"}, "integration": {"preferred": "local"}},
               "limits": {"max_parallel": 2}, "note": "keep me"}
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def test_toggle_preserves_other_keys_and_backs_up(self):
        path = self._config(True)
        result = cost.set_enabled(False, path=path)
        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        doc = json.loads(path.read_text(encoding="utf-8"))
        self.assertFalse(doc["enabled"])
        self.assertEqual(doc["roles"]["fix"]["preferred"], "local")
        self.assertEqual(doc["limits"]["max_parallel"], 2)
        self.assertEqual(doc["note"], "keep me")
        backups = list((paths.state_dir() / "backups").glob("cost_mode-*.json"))
        self.assertTrue(backups)
        # idempotent second call does nothing
        again = cost.set_enabled(False, path=path)
        self.assertFalse(again["changed"])

    def test_unknown_mode_refused(self):
        path = self._config(True)
        result = cost.set_enabled(True, mode="turbo", path=path)
        self.assertFalse(result["ok"])
        self.assertIn("low_cost", result["error"])

    def test_missing_config_is_honest(self):
        result = cost.set_enabled(True, path=Path(self.tmp.name) / "missing.json")
        self.assertFalse(result["ok"])
        self.assertIn("未集成", result["error"])


class TestRemote(TempData):
    def _fixture(self, rows):
        base = Path(self.tmp.name) / "n02"
        (base / "config").mkdir(parents=True)
        (base / "var").mkdir(parents=True)
        (base / "inbox" / "drafts").mkdir(parents=True)
        (base / "config" / "n02.json").write_text(json.dumps({
            "schema": "agenthub.n02.config/1", "db": "var/n02.db",
            "inbox": "inbox/drafts"}), encoding="utf-8")
        os.environ["AGENTHUB_N02_CONFIG"] = str(base / "config" / "n02.json")
        con = sqlite3.connect(str(base / "var" / "n02.db"))
        con.execute("CREATE TABLE tasks (task_id TEXT PRIMARY KEY, state TEXT, goal TEXT, "
                    "submitted_by TEXT, received_at TEXT, expires_at TEXT, template TEXT)")
        for row in rows:
            con.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?)", row)
        con.commit()
        con.close()
        return base

    def test_pending_count_and_no_approval_entry(self):
        # Expiry is evaluated against wall-clock time, so the fixture must not
        # hard-code calendar dates: a fixed "tomorrow" becomes "yesterday" a few
        # days after the test was written and the pending count silently drops.
        now = datetime.now(timezone.utc)
        soon = (now + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        recent = (now - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
        stale = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        older = (now - timedelta(days=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._fixture([
            ("T-1", "RECEIVED", "改一个函数", "chatgpt", recent, soon, "A_quick_fix"),
            ("T-2", "RECEIVED", "过期草稿", "chatgpt", older, stale, "B_parallel_dev"),
            ("T-3", "SUCCEEDED", "已完成", "chatgpt", recent, soon, "C_software_testing"),
        ])
        doc = remote.summary()
        self.assertTrue(doc["available"])
        self.assertEqual(doc["pending"], 1)
        self.assertEqual(doc["expired"], 1)
        self.assertEqual(doc["state"], "PENDING")
        self.assertIn("task-approve", doc["approve_command"])
        self.assertEqual(doc["items"][0]["task_id"], "T-1")
        self.assertIn("面板只做提示", doc["panel_policy"])
        self.assertEqual(panel_api.ALLOWED_ACTIONS & {"approve", "budget", "grant"}, set())

    def test_no_config_is_not_a_failure(self):
        doc = remote.summary()
        self.assertFalse(doc["available"])
        self.assertEqual(doc["pending"], 0)
        self.assertIn("未配置", doc["note"])


class TestReport(TempData):
    def test_failure_reason_maps_to_action(self):
        root = self.make_project("demo", [
            {"step_id": "STEP-01", "title": "写需求", "status": "DONE", "agent": "local",
             "artifacts": [{"path": "inputs/requirements.json", "sha256": ""}]},
            {"step_id": "STEP-02", "title": "跑回归", "status": "FAILED", "agent": "local",
             "reason_code": "TEST_FAILED", "error": "1 failed: test_discount_order"},
            {"step_id": "STEP-03", "title": "收尾", "status": "PENDING", "agent": "local"},
        ])
        art = root / "inputs" / "requirements.json"
        art.parent.mkdir(parents=True)
        art.write_text('{"ok":1}', encoding="utf-8")
        doc = report.build("demo")
        self.assertEqual(doc["counts"]["failed"], 1)
        self.assertEqual(len(doc["failures"]), 1)
        fix = doc["failures"][0]["fix"]
        self.assertIn("测试", fix["label"])
        self.assertTrue(fix["action"])
        self.assertTrue(doc["artifacts"][0]["exists"])
        self.assertIn("失败与修复", doc["report_md"])
        self.assertIn("agenthub.cmd doctor", doc["report_md"])

    def test_hash_mismatch_is_flagged(self):
        root = self.make_project("demo2", [
            {"step_id": "STEP-01", "title": "产物", "status": "DONE", "agent": "local",
             "artifacts": [{"path": "out.txt", "sha256": "0" * 64}]},
        ])
        (root / "out.txt").write_text("real", encoding="utf-8")
        doc = report.build("demo2")
        self.assertTrue(doc["artifacts"][0]["exists"])
        self.assertFalse(doc["artifacts"][0]["verified"])

    def test_missing_artifact_is_reported(self):
        self.make_project("demo3", [
            {"step_id": "STEP-01", "title": "产物", "status": "DONE", "agent": "local",
             "artifacts": [{"path": "never.txt", "sha256": ""}]},
        ])
        doc = report.build("demo3")
        self.assertFalse(doc["artifacts"][0]["exists"])
        self.assertIn("next_steps", doc)
        self.assertTrue(any("缺失产物" in s for s in doc["next_steps"]))


class TestActions(unittest.TestCase):
    def test_approval_and_budget_refused(self):
        for name in ("approve", "remote-approve", "budget-grant", "authorize"):
            with self.assertRaises(panel_api.Refused) as ctx:
                panel_api.action({"action": name})
            self.assertEqual(ctx.exception.code, "UX_FORBIDDEN")

    def test_unknown_action(self):
        with self.assertRaises(panel_api.Refused) as ctx:
            panel_api.action({"action": "delete-everything"})
        self.assertEqual(ctx.exception.code, "UX_UNKNOWN_ACTION")

    def test_cost_mode_requires_bool(self):
        with self.assertRaises(panel_api.Refused):
            panel_api.action({"action": "cost-mode", "enabled": "yes"})

    def test_project_create_needs_goal(self):
        with self.assertRaises(panel_api.Refused):
            panel_api.action({"action": "project-create", "goal": "  "})


class TestDoctors(TempData):
    def test_no_fail_in_merged_snapshot(self):
        doc = doctor.run()
        self.assertNotIn("FAIL", [c["status"] for c in doc["checks"]])
        self.assertGreaterEqual(doc["counts"]["OK"], 8)

    def test_update_protection_list(self):
        doc = update.state()
        names = [i["name"] for i in doc["items"]]
        self.assertIn("projects", names)
        self.assertIn("console-state", names)
        self.assertIn("config", names)
        snap = update.snapshot("test")
        self.assertTrue(Path(snap["path"]).is_file())
        cmp = update.compare("test")
        self.assertTrue(cmp["ok"])


class TestLifecycleShape(TempData):
    def test_status_has_facts(self):
        doc = lifecycle.status()
        for key in ("state", "running", "port", "url", "pid", "log", "last_action"):
            self.assertIn(key, doc)
        self.assertIn(doc["state"], ("RUNNING", "STOPPED", "STARTING_OR_STALE"))

    def test_preflight_passes_in_tree(self):
        failed = [c for c in lifecycle.preflight() if c["status"] == "FAIL"]
        self.assertEqual(failed, [])

    def test_workspace_fallback_mentions_browser(self):
        doc = views.overview()
        self.assertIn("browser", doc["workspace"])
        self.assertTrue(doc["workspace"]["browser"]["url"].endswith("?view=workspace"))


class TestWorkflows(TempData):
    def test_four_entries_have_stages(self):
        doc = workflows.summary()
        self.assertEqual(doc["count"], 4)
        for item in doc["items"]:
            self.assertTrue(item["stages"])
            self.assertIn(item["status"], ("ready", "not_integrated"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
