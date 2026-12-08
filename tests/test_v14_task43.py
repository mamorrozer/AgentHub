# -*- coding: utf-8 -*-
"""TASK43 集成修复的回归测试（不发起任何真实模型请求）。"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch

import agenthub_data_root  # noqa: E402
from pathlib import Path

from personal import core
from personal.v14 import memory


def _project(name: str) -> Path:
    agenthub_data_root.reset_entries()
    root = Path(tempfile.mkdtemp(prefix="task43_%s_" % name))
    core.project_init(root, "TASK43 测试项目 %s" % name)
    return root


class MemoryIsolationTests(unittest.TestCase):
    def setUp(self):
        self.a = _project("a")
        self.b = _project("b")

    def tearDown(self):
        shutil.rmtree(self.a, ignore_errors=True)
        shutil.rmtree(self.b, ignore_errors=True)

    def test_hook_is_per_project_not_global_singleton(self):
        hook_a = memory.hook_for(self.a)
        hook_b = memory.hook_for(self.b)
        self.assertIsNot(hook_a, hook_b)
        self.assertEqual(memory.hook_for(self.a), hook_a)

        hook_a.remember("lesson", "A 项目的教训")
        hook_b.remember("lesson", "B 项目的教训")
        a_text = json.dumps(memory.recall(self.a, ""), ensure_ascii=False)
        b_text = json.dumps(memory.recall(self.b, ""), ensure_ascii=False)
        self.assertIn("A 项目的教训", a_text)
        self.assertNotIn("B 项目的教训", a_text)
        self.assertIn("B 项目的教训", b_text)
        self.assertNotIn("A 项目的教训", b_text)

    def test_parallel_writes_do_not_overwrite_each_other(self):
        def worker(index: int):
            memory.remember(self.a, "note", "并行写入 %02d" % index)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        records = memory.recall(self.a, "", limit=100)["records"]
        texts = {r["text"] for r in records}
        self.assertEqual(len([t for t in texts if t.startswith("并行写入")]), 12)

    def test_windows_exclusive_create_race_retries_if_lock_disappears(self):
        lock = memory.memory_dir(self.a) / "records.lock"
        real_open = os.open
        calls = 0

        def open_with_create_race(*args):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise PermissionError(13, "Permission denied", str(lock))
            return real_open(*args)

        with patch.object(memory.os, "open", side_effect=open_with_create_race):
            with memory._locked(self.a):
                self.assertTrue(lock.is_file())

        self.assertEqual(calls, 2)
        self.assertFalse(lock.exists())

    def test_batch_flush_from_main_line(self):
        hook = memory.hook_for(self.a)
        for i in range(3):
            hook.enqueue("lesson", "批量教训 %d" % i)
        self.assertEqual(hook.flush()["written"], 3)
        self.assertEqual(hook.flush()["written"], 0)


class PromptAndContractTests(unittest.TestCase):
    def setUp(self):
        self.root = _project("prompt")
        (self.root / "inputs").mkdir(exist_ok=True)
        (self.root / "inputs" / "contract.md").write_text(
            "# 契约\n\n## 验收条件\n- 必须输出 results/x.json\n", encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_build_steps_keeps_plan_contract(self):
        specs = [{
            "step_id": "STEP-01", "title": "实现", "role": "implement", "agent": "codex",
            "expected_artifacts": ["src/x.py"], "depends_on": [],
            "prompt": "写 src/x.py",
            "inputs": ["inputs/contract.md"],
            "acceptance_criteria": ["src/x.py 可导入", "不得联网"],
            "budget": {"unit": "launches", "max_launches": 2},
            "timeout_seconds": 42,
        }]
        steps = core.build_steps(specs, "目标")
        step = steps[0]
        self.assertEqual(step["timeout_seconds"], 42)
        self.assertEqual(step["budget"]["max_launches"], 2)
        self.assertEqual(step["inputs"], ["inputs/contract.md"])
        self.assertEqual(step["acceptance_criteria"], ["src/x.py 可导入", "不得联网"])

        prompt = core._prompt_for(step, self.root)
        self.assertIn("验收条件", prompt)
        self.assertIn("src/x.py 可导入", prompt)
        self.assertIn("必须输出 results/x.json", prompt)

    def test_prompt_includes_memory_but_keeps_acceptance(self):
        memory.remember(self.root, "lesson", "上次测试没有清理临时文件")
        steps = core.build_steps([{
            "step_id": "STEP-02", "title": "测试", "role": "tests", "agent": "local",
            "expected_artifacts": ["tests/test_x.py"], "depends_on": [],
            "prompt": "写测试", "acceptance_criteria": ["测试必须真实执行"],
        }], "目标")
        prompt = core._prompt_for(steps[0], self.root)
        self.assertIn("上次测试没有清理临时文件", prompt)
        self.assertIn("测试必须真实执行", prompt)


class ReviewReportTests(unittest.TestCase):
    def setUp(self):
        self.root = _project("review")
        self.code = self.root / "src" / "calc.py"
        self.code.parent.mkdir(parents=True, exist_ok=True)
        self.code.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_readonly_review_report_is_host_synthesized(self):
        run_root = self.root / ".agenthub_personal" / "review_run"
        run_root.mkdir(parents=True, exist_ok=True)
        (run_root / "state.json").write_text(json.dumps({
            "session_id": "CONV-1",
            "launch": {"conversation_id": "CONV-1"},
            "status": "RESULT_READY",
            "artifacts": {"artifacts": [
                {"path": "results/independent_review.md", "present": False,
                 "reason": "ARTIFACT_MISSING"}], "verified": False},
            "client_report": {"text": "结论：PASS\n未发现阻断级缺陷。", "requested_model": "claude-sonnet-5-5-medium"},
        }, ensure_ascii=False), encoding="utf-8")
        task = {"role": "review", "step_id": "STEP-05B",
                "expected_artifacts": ["results/independent_review.md"]}

        path = core._synthesize_review_report(run_root, json.loads(
            (run_root / "state.json").read_text(encoding="utf-8")), task)
        self.assertIsNotNone(path)
        body = path.read_text(encoding="utf-8")
        self.assertIn("只读会话", body)
        self.assertIn("PASS", body)
        # 被审查代码未被修改（与原内容逐字节一致）
        self.assertEqual(self.code.read_text(encoding="utf-8"),
                         "def add(a, b):\n    return a + b\n")


if __name__ == "__main__":
    unittest.main()
