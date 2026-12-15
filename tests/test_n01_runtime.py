# -*- coding: utf-8 -*-
"""N01 关键场景验证（只验证必要场景，不建新的全量门禁）。

覆盖：
  1 正确版本：doctor 在本快照上通过，组件全部位于程序根内；
  2 错误版本：发行渠道 + 摘要不符 → handshake REFUSE；
  3 路径变化：整树复制到新路径后摘要不变、路径随程序根解析；
  4 跨版本导入：旧 PYTHONPATH 抢先导入其它根 → doctor FAIL；
  5 用户数据保留：install_guard 覆盖程序文件但不动项目/记忆/授权；
  6 切换机制：register/activate 正常，源码漂移默认拒绝、显式允许才继续；
  7 旧 MCP 绑定：指向程序根之外的绑定被识别。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
PY = str(PY) if Path(PY).is_file() else sys.executable
IGNORE = shutil.ignore_patterns(".venv", "data", "projects", "node_modules", "__pycache__",
                                "evidence", "runtime", ".git", "*.pyc")


def copy_tree(dst: Path) -> Path:
    shutil.copytree(ROOT, dst, ignore=IGNORE)
    return dst


def run_py(code: str, *, cwd=None, env_extra=None, timeout=90) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME"}}
    env["PYTHONPATH"] = str(cwd or ROOT)
    env.update(env_extra or {})
    return subprocess.run([PY, "-B", "-X", "utf8", "-c", code], cwd=str(cwd or ROOT),
                          capture_output=True, text=True, encoding="utf-8", timeout=timeout, env=env)


def run_module(args, *, cwd=None, env_extra=None, timeout=90) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME"}}
    env["PYTHONPATH"] = str(cwd or ROOT)
    env.update(env_extra or {})
    return subprocess.run([PY, "-B", "-X", "utf8", "-m", "agenthub_runtime"] + args,
                          cwd=str(cwd or ROOT), capture_output=True, text=True,
                          encoding="utf-8", timeout=timeout, env=env)


class N01RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="n01_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_local_bridge_audit_log_is_runtime_not_source(self):
        from agenthub_runtime.version import source_digest

        root = self.tmp / "digest"
        runtime_log = root / "tools" / "local_bridge" / "var" / "audit.jsonl"
        runtime_log.parent.mkdir(parents=True)
        runtime_log.write_text('{"event":"first"}\n', encoding="utf-8")
        first = source_digest(root)["sha256"]
        runtime_log.write_text('{"event":"second"}\n', encoding="utf-8")
        second = source_digest(root)["sha256"]
        self.assertEqual(first, second)

    # 1 正确版本
    def test_01_doctor_on_current_snapshot(self):
        result = run_module(["doctor", "--json"])
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        doc = json.loads(result.stdout)
        self.assertIn(doc["status"], ("OK", "WARN"))
        self.assertEqual(doc["identity"]["source_digest"], doc["source"]["sha256"])
        for row in doc["components"]:
            self.assertTrue(row["path_exists"], row["id"])
            if row["resolved_inside"] is not None:
                self.assertTrue(row["resolved_inside"], "%s resolved outside" % row["id"])

    # 2 错误版本
    def test_02_release_with_wrong_digest_is_refused(self):
        target = copy_tree(self.tmp / "wrong")
        manifest = json.loads((target / "VERSION.json").read_text(encoding="utf-8"))
        manifest["channel"] = "release"
        manifest["source_digest"] = "sha256:" + "0" * 64
        (target / "VERSION.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                             encoding="utf-8")
        code = ("import json,sys;"
                "from agenthub_runtime import handshake;"
                "d=handshake.hello('panel');"
                "print(json.dumps(d))")
        result = run_py(code, cwd=target)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        doc = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(doc["status"], "REFUSE")
        self.assertFalse(doc["compatible"])
        codes = {i["code"] for i in doc["issues"]}
        self.assertIn("SOURCE_MODIFIED", codes)

    # 3 路径变化
    def test_03_copy_to_new_path_keeps_digest(self):
        target = copy_tree(self.tmp / "moved")
        result = run_module(["doctor", "--json"], cwd=target)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        doc = json.loads(result.stdout)
        self.assertEqual(Path(doc["app_root"]).resolve(), target.resolve())
        self.assertEqual(doc["identity"]["source_digest"], doc["source"]["sha256"])
        for row in doc["components"]:
            self.assertTrue(Path(row["declared_path"]).is_relative_to(target.resolve()), row["id"])
        self.assertNotEqual(doc["status"], "FAIL")

    # 4 跨版本导入
    def test_04_foreign_pythonpath_detected(self):
        target = copy_tree(self.tmp / "app")
        foreign = self.tmp / "foreign"
        (foreign / "personal").mkdir(parents=True)
        (foreign / "personal" / "__init__.py").write_text("VERSION='0.0-old'\n", encoding="utf-8")
        (foreign / "VERSION.json").write_text(json.dumps({
            "schema": "agenthub.release/1", "product": "AgentHub", "version": "1.4.2",
            "channel": "dev", "build_id": "20200101-OLD",
            "source_digest": "sha256:" + "1" * 64}), encoding="utf-8")
        neutral = self.tmp / "neutral"
        neutral.mkdir()
        code = ("import json,agenthub_runtime.doctor as d;"
                "print(json.dumps(d.doctor()))")
        result = run_py(code, cwd=neutral,
                        env_extra={"PYTHONPATH": os.pathsep.join([str(foreign), str(target)])})
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        doc = json.loads(result.stdout.strip().splitlines()[-1])
        failing = [c["id"] for c in doc["checks"] if c["level"] == "FAIL"]
        self.assertIn("import.personal", failing)
        self.assertEqual(doc["status"], "FAIL")

    # 5 用户数据保留
    def test_05_install_keeps_user_data(self):
        target = self.tmp / "install"
        (target / "projects" / "demo" / ".agenthub_personal").mkdir(parents=True)
        (target / "projects" / "demo" / ".agenthub_personal" / "state.json").write_text(
            '{"task_history":[1,2,3]}', encoding="utf-8")
        (target / "data").mkdir()
        (target / "data" / "memory.json").write_text('{"memo":"keep"}', encoding="utf-8")
        (target / "auth").mkdir()
        (target / "auth" / "token.txt").write_text("secret-token", encoding="utf-8")
        (target / "src" / "personal" / "panel").mkdir(parents=True)
        (target / "src" / "personal" / "panel" / "server.py").write_text("OLD", encoding="utf-8")
        (target / "notes-user.md").write_text("my notes", encoding="utf-8")

        sys.path.insert(0, str(ROOT))
        from agenthub_runtime import install_guard
        before = install_guard.audit(target)
        # The test temp root may be inside this checkout. Use a sibling source
        # tree so the product's nested-install refusal remains unchanged.
        source = copy_tree(self.tmp / "source")
        report = install_guard.apply(source, target)
        after = install_guard.audit(target)

        self.assertTrue(report["ok"], json.dumps(report, ensure_ascii=False)[:800])
        self.assertTrue(report["protected_preserved"])
        self.assertEqual([p["sha256"] for p in before["protected"]],
                         [p["sha256"] for p in after["protected"]])
        self.assertEqual((target / "projects/demo/.agenthub_personal/state.json").read_text(
            encoding="utf-8"), '{"task_history":[1,2,3]}')
        self.assertEqual((target / "data/memory.json").read_text(encoding="utf-8"),
                         '{"memo":"keep"}')
        self.assertEqual((target / "auth/token.txt").read_text(encoding="utf-8"), "secret-token")
        self.assertTrue((target / "notes-user.md").is_file())
        self.assertEqual((target / "src/personal/panel/server.py").read_text(encoding="utf-8").strip()[:3],
                         ROOT.joinpath("src/personal/panel/server.py").read_text(
                             encoding="utf-8").strip()[:3])

    # 6 切换机制
    def test_06_switch_and_drift_guard(self):
        target = copy_tree(self.tmp / "devtree")
        selector = self.tmp / "selector"
        env = {"AGENTHUB_RUNTIME_SELECTOR": str(selector)}
        register = run_module(["switch", "register", "--profile", "dev",
                               "--app-root", str(target)], cwd=target, env_extra=env)
        self.assertEqual(register.returncode, 0, register.stderr[-2000:])
        activate = run_module(["switch", "activate", "--profile", "dev",
                               "--app-root", str(target)], cwd=target, env_extra=env)
        self.assertEqual(activate.returncode, 0, activate.stderr[-2000:])
        pointer = json.loads((selector / "ACTIVE_BASELINE.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(pointer["active"]["app_root"]).resolve(), target.resolve())

        # 不带 --app-root 时按当前程序根解析，避免手写路径
        status = run_module(["switch", "status"], cwd=target, env_extra=env)
        self.assertEqual(status.returncode, 0, status.stderr[-2000:])
        self.assertTrue(json.loads(status.stdout)["present"])

        drift_file = target / "src" / "personal" / "panel" / "server.py"
        with drift_file.open("a", encoding="utf-8") as fh:
            fh.write("\n# drift\n")
        refused = run_module(["switch", "activate", "--profile", "dev",
                              "--app-root", str(target)], cwd=target, env_extra=env)
        self.assertNotEqual(refused.returncode, 0)
        allowed = run_module(["switch", "activate", "--profile", "dev", "--allow-drift",
                              "--app-root", str(target)], cwd=target, env_extra=env)
        self.assertEqual(allowed.returncode, 0, allowed.stderr[-2000:])
        self.assertIn('"drift": true', allowed.stdout.replace("True", "true"))

    # 7 旧 MCP 绑定
    def test_07_stale_mcp_binding_detected(self):
        target = copy_tree(self.tmp / "bind")
        shadow = self.tmp / "old_release"
        shadow.mkdir()
        (shadow / "controller").mkdir()
        (shadow / "controller" / "mcp_server.py").write_text("# old\n", encoding="utf-8")
        binding = {"mcpServers": {
            "agenthub-controller": {
                "command": str(shadow / "python.exe"),
                "args": ["-u", str(shadow / "controller" / "mcp_server.py")],
                "env": {"PYTHONPATH": str(shadow)}},
            "agenthub-legacy": {
                "command": str(shadow / "python.exe"),
                "args": ["-u", str(shadow / "gone" / "server.py")]}}}
        # The stale binding belongs to this installation. Unrelated ancestor
        # configs now require explicit AGENTHUB_MCP_CONFIGS selection.
        (target / ".mcp.json").write_text(json.dumps(binding), encoding="utf-8")
        sys.path.insert(0, str(target))
        from agenthub_runtime import bindings
        doc = bindings.scan(target)
        codes = {i["code"] for i in doc["issues"]}
        self.assertIn("MCP_INTERPRETER_MISSING", codes)
        self.assertIn("MCP_BINDING_OUTSIDE_APP_ROOT", codes)
        self.assertIn("MCP_SCRIPT_MISSING", codes)
        sys.path.remove(str(target))


if __name__ == "__main__":
    unittest.main(verbosity=2)
