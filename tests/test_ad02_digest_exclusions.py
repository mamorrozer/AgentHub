# -*- coding: utf-8 -*-
"""AD02 回归：源码摘要排除集与 runtime_switch fail-closed。

背景
----
v0.4.2-preview 候选被独立验收判 NO-GO：``install.cmd`` 写入
``.af04_state/install_checkpoint.json``、``start.cmd`` 改写
``config/panel_port.json``，这两个运行期写入被计入不可变源码摘要，导致
干净安装后 369 项测试中 3 项失败、``runtime_switch activate`` 抛
``ValueError`` traceback。

本测试锁定修复后的契约，分三层：

1. **排除生效**：运行期状态写入后 ``source_digest`` 恒定；
2. **保护未误伤**：策略文件、真实测试源码、example 配置仍被计入，改动必须
   改变摘要；
3. **失败闭合**：``runtime_switch`` 在摘要漂移时拒绝激活，返回非零码与
   结构化错误，绝不打印 traceback、绝不在校验失败后继续激活。

测试只操作临时目录，不写程序根、不碰生产 data root。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agenthub_runtime import version as V


# 摘要必须覆盖的“真源码”样本
PROTECTED = (
    "agenthub_runtime/version.py",
    "token_saver/config.json",
    "tools/l03/fixtures/project/src/config.json",
    "tools/browser/SHA256SUMS.txt",
    "tools/l03/MANIFEST.json",
    "config/authority_policy.json",
    "config/quota_policy.json",
    "config/worker_policy.json",
    "antigravity/tests/test_sample.py",
    "tools/local_bridge/config/projects.example.json",
)

# 摘要必须排除的“运行期状态”样本
EXCLUDED = (
    "config/panel_port.json",
    "config/collab_entry.json",
    "config/migration.json",
    "config/data_root.json",
    "antigravity/tests/TEST_RESULTS.json",
    "client_integration/tests/TEST_RESULTS.json",
    "tools/local_bridge/config/demo.json",
    "tools/local_bridge/config/projects.json",
    ".af04_state/install_checkpoint.json",
    ".af04_state/l05.pid.json",
    ".af04_state/diagnostics/probe.json",
    ".af04_backup/old.json",
    ".ahmig/plan.json",
)


class DigestExclusionTests(unittest.TestCase):
    """排除集与保护集的最小树验证。"""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="ah_ad02_")
        self.root = Path(self._tmp)
        self._build()

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _build(self):
        for rel in PROTECTED:
            self._write(rel, "# source\n")
        for rel in EXCLUDED:
            self._write(rel, '{"state": 1}\n')

    def _write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _digest(self):
        return V.source_digest(self.root)

    def _rels(self):
        return {rel for _, rel in V._iter_source_files(self.root)}

    # ---------------------------------------------------------------- 排除生效
    def test_01_runtime_state_never_enters_digest(self):
        rels = self._rels()
        leaked = [rel for rel in EXCLUDED if rel in rels]
        self.assertEqual([], leaked, "运行期状态泄漏进源码摘要：%s" % leaked)

    def test_02_protected_files_stay_in_digest(self):
        rels = self._rels()
        missing = [rel for rel in PROTECTED if rel not in rels]
        self.assertEqual([], missing, "受保护文件被误排除：%s" % missing)

    def test_03_runtime_writes_keep_digest_stable(self):
        """模拟 install / 首启 / 再启 / 测试产物的写入序列，摘要必须恒定。"""
        baseline = self._digest()

        # install.cmd -> .af04_state
        self._write(".af04_state/install_checkpoint.json", '{"step": "installed"}\n')
        self._write(".af04_state/logs/install.log", "log line\n")
        self.assertEqual(baseline["sha256"], self._digest()["sha256"], "安装检查点改变了摘要")

        # 首次启动 -> panel_port.json 落盘
        self._write("config/panel_port.json", '{"port": 8765, "written_at": "2026-12-07T00:00:00"}\n')
        self.assertEqual(baseline["sha256"], self._digest()["sha256"], "首次启动改变了摘要")

        # 再次启动 -> 同一个文件被改写
        self._write("config/panel_port.json", '{"port": 8765, "written_at": "2026-12-07T09:30:00"}\n')
        self.assertEqual(baseline["sha256"], self._digest()["sha256"], "再次启动改变了摘要")

        # 声明 / 迁移流程
        self._write("config/collab_entry.json", '{"entry": "x"}\n')
        self._write("config/migration.json", '{"version": 1}\n')
        self.assertEqual(baseline["sha256"], self._digest()["sha256"], "声明文件改变了摘要")

        # 测试产物
        self._write("antigravity/tests/TEST_RESULTS.json", '{"total": 19, "passed": 19}\n')
        self._write("client_integration/tests/TEST_RESULTS.json", '{"total": 1}\n')
        self.assertEqual(baseline["sha256"], self._digest()["sha256"], "测试产物改变了摘要")

        # local_bridge 首次生成
        self._write("tools/local_bridge/config/demo.json", '{"demo": true}\n')
        self._write("tools/local_bridge/config/projects.json", '{"projects": []}\n')
        self.assertEqual(baseline["sha256"], self._digest()["sha256"], "local_bridge 生成文件改变了摘要")

        # 摘要集合大小自始至终不变
        self.assertEqual(baseline["files"], self._digest()["files"])

    # -------------------------------------------------------------- 保护未误伤
    def test_04_policy_edits_still_change_digest(self):
        for rel in ("config/authority_policy.json",
                    "config/quota_policy.json",
                    "config/worker_policy.json"):
            with self.subTest(policy=rel):
                before = self._digest()["sha256"]
                path = self.root / rel
                path.write_text(path.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
                self.assertNotEqual(before, self._digest()["sha256"], "%s 被改动却未检出" % rel)

    def test_05_source_edit_still_changes_digest(self):
        before = self._digest()["sha256"]
        self._write("agenthub_runtime/version.py", "# source\n# edited\n")
        self.assertNotEqual(before, self._digest()["sha256"], "源码被改动却未检出")

    def test_06_example_config_still_changes_digest(self):
        before = self._digest()["sha256"]
        self._write("tools/local_bridge/config/projects.example.json", '{"projects": ["demo"]}\n')
        self.assertNotEqual(before, self._digest()["sha256"], "example 配置被改动却未检出")

    # ------------------------------------------------------------ 打包/摘要一致
    def test_07_guard_and_digest_agree_on_runtime_state(self):
        """打包与摘要的运行期策略不得冲突。

        ``demo.json`` 两侧都排除（不发行、不计摘要）；
        ``projects.json`` 只排除摘要——包内必须发行一份被
        ``build_release.clean_k07()`` 清空的项目列表，所以打包侧不能拒它，
        否则构建直接失败。
        """
        scripts = str(V.APP_ROOT / "scripts")
        added = scripts not in sys.path
        if added:
            sys.path.insert(0, scripts)
        try:
            import release_guard as guard
        finally:
            if added:
                sys.path.remove(scripts)

        for name in (".af04_state", ".af04_backup", ".ahmig"):
            self.assertIn(name, V.DIGEST_EXCLUDE_DIRS, "%s 未被摘要排除" % name)
            self.assertIn(name, guard.EXCLUDE_DIR_NAMES, "%s 未被打包排除" % name)

        # 两侧都排除：运行期生成、从不发行
        self.assertTrue(V._under_excluded_rel("tools/local_bridge/config/demo.json"))
        self.assertTrue(guard.is_excluded("tools/local_bridge/config/demo.json"))

        # 只排除摘要：发行清空版，安装后会被改写
        self.assertTrue(V._under_excluded_rel("tools/local_bridge/config/projects.json"),
                        "projects.json 必须排除出摘要，否则安装后改写会造成 SOURCE_MODIFIED")
        self.assertFalse(guard.is_excluded("tools/local_bridge/config/projects.json"),
                         "projects.json 不得从包里拒绝，build_release.clean_k07 需要它存在")

        # 反向保护：策略文件与模板在两侧都不得被排除
        for rel in ("config/authority_policy.json",
                    "config/quota_policy.json",
                    "config/worker_policy.json",
                    "tools/local_bridge/config/projects.example.json"):
            self.assertFalse(V._under_excluded_rel(rel), "%s 被摘要误排除" % rel)
            self.assertFalse(guard.is_excluded(rel), "%s 被打包误排除" % rel)


class SwitchFailClosedTests(unittest.TestCase):
    """runtime_switch 在完整性校验失败时必须 fail-closed 且可诊断。"""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="ah_ad02_switch_")
        self.root = Path(self._tmp)

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _run(self, argv):
        from agenthub_runtime import cli as cli_mod
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli_mod.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_08_drift_refusal_is_structured_and_nonzero(self):
        from agenthub_runtime import cli as cli_mod
        drift = ValueError("基线 dev 源码已漂移（记录 sha256:aaaa / 实际 sha256:bbbb）；确认后加 --allow-drift")
        with mock.patch.object(cli_mod.switch, "activate", side_effect=drift):
            rc, out, err = self._run(
                ["switch", "activate", "--profile", "dev", "--app-root", str(self.root)])

        self.assertEqual(2, rc, "漂移拒绝必须返回非零退出码")
        combined = out + err
        self.assertNotIn("Traceback", combined, "不得以 traceback 形式暴露")
        doc = json.loads(out)
        self.assertEqual("agenthub.runtime.switch-error/1", doc["schema"])
        self.assertFalse(doc["ok"])
        self.assertEqual("activate", doc["action"])
        self.assertEqual("dev", doc["profile"])
        self.assertEqual("SWITCH_REFUSED", doc["error"]["code"])
        self.assertEqual("ValueError", doc["error"]["type"])
        self.assertIn("源码已漂移", doc["error"]["message"], "原始异常信息必须保留")
        self.assertTrue(doc["hint"])

    def test_09_register_error_is_structured_and_nonzero(self):
        from agenthub_runtime import cli as cli_mod
        with mock.patch.object(cli_mod.switch, "register",
                               side_effect=ValueError("profile 非法")):
            rc, out, err = self._run(
                ["switch", "register", "--profile", "dev", "--app-root", str(self.root)])

        self.assertEqual(2, rc)
        self.assertNotIn("Traceback", out + err)
        doc = json.loads(out)
        self.assertEqual("register", doc["action"])
        self.assertEqual("SWITCH_REFUSED", doc["error"]["code"])

    def test_10_activation_does_not_proceed_after_refusal(self):
        """拒绝后不得继续调用写指针的逻辑。"""
        from agenthub_runtime import cli as cli_mod
        drift = ValueError("基线 dev 源码已漂移")
        with mock.patch.object(cli_mod.switch, "activate", side_effect=drift):
            with mock.patch.object(cli_mod.switch, "_atomic_write_json") as writer:
                rc, _, _ = self._run(
                    ["switch", "activate", "--profile", "dev", "--app-root", str(self.root)])
        self.assertEqual(2, rc)
        self.assertFalse(writer.called, "拒绝后仍写入了 selector 状态")

    def test_11_unknown_action_exits_via_argparse(self):
        """非 ValueError 的控制流不受影响：未知 action 仍由 argparse 拦截。"""
        with self.assertRaises(SystemExit):
            self._run(["switch", "bogus"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
