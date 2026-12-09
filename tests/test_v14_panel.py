"""V1.4 面板 HTTP 集成测试（unittest 版）。

自己在随机空闲端口拉起 personal.panel.server 子进程，逐项验证：
静态资源、模式限额、适配器状态、并行上限、首页七要素、草稿/执行/会话/记忆/
工具、V1.3 兼容 API、对话→修改→应用链路、错误分支。

写操作只落在测试专用项目 ``projects/V14面板集成测试``（每次运行前重建），
真实执行（模型调用）不在本测试范围内。
"""
from __future__ import annotations

import json
import http.cookiejar
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import tempfile
ROOT = Path(__file__).resolve().parents[1]
if str(os.environ.get("AGENTHUB_DATA_ROOT_MODE") or "").strip().lower() == "test" and os.environ.get("AGENTHUB_TEST_DATA_ROOT"):
    DATA_ROOT = Path(os.environ["AGENTHUB_TEST_DATA_ROOT"]).resolve()
elif os.environ.get("AGENTHUB_DATA_DIR"):
    DATA_ROOT = Path(os.environ["AGENTHUB_DATA_DIR"]).resolve()
else:
    DATA_ROOT = Path(tempfile.mkdtemp(prefix="v14panel_")).resolve()
SAMPLE = ""
TEST_PROJECT_NAME = "V14面板集成测试"
TEST_PROJECT = "projects/" + TEST_PROJECT_NAME


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class PanelHttpTest(unittest.TestCase):
    proc = None
    base = ""

    # ---------------------------------------------------------------- setup
    @classmethod
    def setUpClass(cls):
        global DATA_ROOT, SAMPLE
        cls._old_data_dir = os.environ.get("AGENTHUB_DATA_DIR")
        cls._old_mode = os.environ.get("AGENTHUB_DATA_ROOT_MODE")
        cls._old_test_root = os.environ.get("AGENTHUB_TEST_DATA_ROOT")
        cls._data_tmp = __import__("tempfile").TemporaryDirectory(prefix="agenthub-panel-test-")
        cls.addClassCleanup(cls.tearDownClass)
        DATA_ROOT = Path(cls._data_tmp.name).resolve()
        import agenthub_data_root
        agenthub_data_root.reset_entries()
        os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
        os.environ["AGENTHUB_TEST_DATA_ROOT"] = str(DATA_ROOT)
        os.environ.pop("AGENTHUB_DATA_DIR", None)
        from personal import core
        from personal import workbench
        sample = DATA_ROOT / "projects" / "imp__ext_sample"
        core.project_init(sample, "合成面板回归项目：运行项目内 unittest")
        (sample / "tests").mkdir(parents=True, exist_ok=True)
        (sample / "tests" / "test_sample.py").write_text(
            "import unittest\nclass SampleTests(unittest.TestCase):\n"
            "    def test_fixture(self): self.assertEqual(2 + 3, 5)\n", encoding="utf-8")
        specs = [
            {"step_id": "STEP-01", "title": "生成需求输入", "role": "requirements",
             "agent": "local", "expected_artifacts": ["inputs/requirements.json"], "depends_on": []},
            {"step_id": "STEP-04", "title": "运行本地测试", "role": "verify", "agent": "local",
             "expected_artifacts": ["results/test_results.json", "results/test_stdout.log",
                                    "results/test_stderr.log"], "depends_on": ["STEP-01"]},
        ]
        core.configure_steps(sample, specs)
        req = sample / "inputs" / "requirements.json"
        req.parent.mkdir(parents=True, exist_ok=True)
        req.write_text('{"fixture":"synthetic panel test"}\n', encoding="utf-8")
        core._apply_result(sample, specs[0], {"status": "RESULT_READY",
                           "artifacts": [{"path": "inputs/requirements.json"}]}, reserved=False)
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "unittest",
                               "discover", "-s", "tests", "-v"], cwd=str(sample),
                              capture_output=True, text=True, encoding="utf-8", timeout=30)
        (sample / "results").mkdir(parents=True, exist_ok=True)
        stdout = proc.stdout + proc.stderr
        ran = next((line.strip() for line in stdout.splitlines() if line.strip().startswith("Ran ")), "")
        result_doc = {"status": "PASSED" if proc.returncode == 0 and ran else "FAILED",
                      "exit_code": proc.returncode, "ran_line": ran}
        (sample / "results" / "test_results.json").write_text(
            json.dumps(result_doc, ensure_ascii=False) + "\n", encoding="utf-8")
        (sample / "results" / "test_stdout.log").write_text(proc.stdout, encoding="utf-8")
        (sample / "results" / "test_stderr.log").write_text(proc.stderr, encoding="utf-8")
        core._apply_result(sample, specs[1], {"status": "RESULT_READY", "artifacts": [
            {"path": "results/test_results.json"}, {"path": "results/test_stdout.log"},
            {"path": "results/test_stderr.log"}]}, reserved=False)
        if proc.returncode != 0 or not ran:
            raise RuntimeError("synthetic Panel fixture unittest failed: %s" % stdout[-1000:])
        workbench.register_project(str(sample), "合成面板测试项目",
                                   "合成面板回归项目：运行项目内 unittest")
        from personal.v14 import conversation
        conversation.save_draft(sample, {"id": "SYNTHETIC-PANEL-DRAFT", "goal": "合成面板回归项目",
                                         "mode": "balanced", "source": "synthetic-test-fixture",
                                         "revision": 1, "applied": True, "steps": []})
        SAMPLE = str(sample)
        test_dir = DATA_ROOT / "projects" / TEST_PROJECT_NAME
        if test_dir.exists():
            shutil.rmtree(test_dir)
        port = _free_port()
        cls.base = "http://127.0.0.1:%d" % port
        cls.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        py = ROOT / ".venv" / "Scripts" / "python.exe"
        if not py.is_file():
            py = Path(sys.executable)
        cls.proc = subprocess.Popen(
            [str(py), "-B", "-X", "utf8", "-m", "personal.panel.server", "--port", str(port)],
            cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
                     AGENTHUB_DATA_ROOT_MODE="test",
                     AGENTHUB_TEST_DATA_ROOT=str(DATA_ROOT)),
        )
        deadline = time.time() + 40
        while time.time() < deadline:
            try:
                # Match a browser: visit the page to acquire its HttpOnly
                # session cookie and the same-origin state token before APIs.
                with cls.opener.open(cls.base + '/', timeout=5) as response:
                    page = response.read().decode('utf-8')
                match = re.search(r"'X-L05-Token':'([0-9a-f]+)'", page)
                if not match:
                    raise RuntimeError('panel page did not supply its state token')
                cls.state_token = match.group(1)
                cls.get("/api/projects")
                return
            except Exception:
                if cls.proc.poll() is not None:
                    raise RuntimeError("面板进程提前退出，返回码 %s" % cls.proc.returncode)
                time.sleep(0.3)
        raise RuntimeError("面板未在 40 秒内就绪：%s" % cls.base)

    @classmethod
    def tearDownClass(cls):
        if cls.proc and cls.proc.poll() is None:
            cls.proc.terminate()
            try:
                cls.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
        if cls._data_tmp:
            cls._data_tmp.cleanup()
        if cls._old_data_dir is None:
            os.environ.pop("AGENTHUB_DATA_DIR", None)
        else:
            os.environ["AGENTHUB_DATA_DIR"] = cls._old_data_dir
        for key, value in (("AGENTHUB_DATA_ROOT_MODE", cls._old_mode),
                           ("AGENTHUB_TEST_DATA_ROOT", cls._old_test_root)):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        import agenthub_data_root
        agenthub_data_root.reset_entries()

    # ------------------------------------------------------------- helpers
    @classmethod
    def get(cls, path, **params):
        url = cls.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        with cls.opener.open(url, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))

    @classmethod
    def post(cls, path, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(cls.base + path, data=data,
                                     headers={"Content-Type": "application/json",
                                              "Origin": cls.base,
                                              "Sec-Fetch-Site": "same-origin",
                                              "X-L05-Token": cls.state_token},
                                     method="POST")
        with cls.opener.open(req, timeout=120) as r:
            return json.loads(r.read().decode("utf-8"))

    def data(self, res, hint=""):
        self.assertIsInstance(res, dict)
        self.assertIs(res.get("ok"), True, "%s 返回失败：%s" % (hint, str(res.get("error"))[:200]))
        return res.get("data")

    # --------------------------------------------------------------- tests
    def test_01_static_assets(self):
        for path in ("/", "/app.js", "/v14.css", "/style.css"):
            with urllib.request.urlopen(self.base + path, timeout=20) as r:
                body = r.read()
            self.assertEqual(r.status, 200, path)
            self.assertTrue(len(body) > 0, path)

    def test_02_modes(self):
        data = self.data(self.get("/api/v14/modes"), "modes")
        ids = [m["mode"] for m in data["modes"]]
        self.assertEqual(ids, ["fast", "balanced", "deep"])
        self.assertEqual(data.get("default_mode"), "balanced")
        expected = {"fast": (6, 2, 1), "balanced": (10, 2, 2), "deep": (16, 3, 4)}
        for m in data["modes"]:
            for key in ("budget", "max_parallel", "max_repair_rounds",
                        "allowed_models", "denied_models"):
                self.assertIn(key, m, m["mode"])
            self.assertEqual((m["budget"], m["max_parallel"], m["max_repair_rounds"]),
                             expected[m["mode"]], m["mode"])
            self.assertIn("*opus*", m["denied_models"])

    def test_03_adapters_and_parallel(self):
        data = self.data(self.get("/api/v14/adapters"), "adapters")
        for key in ("planner", "memory", "adaptive"):
            self.assertTrue(data[key].get("status"), key)
        par = self.data(self.get("/api/v14/parallel"), "parallel")
        self.assertIn("max_concurrent_projects", par)

    def test_04_home_seven_elements(self):
        projects = self.data(self.get("/api/projects"), "projects")
        self.assertTrue(projects.get("projects"))
        home = self.data(self.get("/api/v14/home", project=SAMPLE), "home")
        for key in ("goal", "mode", "counts", "progress", "running", "division", "errors",
                    "artifacts", "next", "quota", "stats", "plan", "memory", "sessions"):
            self.assertIn(key, home)
        self.assertTrue(home.get("goal"))
        self.assertIn("percent", home["progress"])
        self.assertTrue(any(a["kind"] in ("DELIVER", "DONE") for a in home["next"]))
        self.assertGreater(home["artifacts"]["verified"], 0)
        self.assertTrue(home["division"])
        self.assertEqual(home["quota"]["quota"], "UNKNOWN")

    def test_05_state_sources(self):
        draft = self.data(self.get("/api/v14/draft", project=SAMPLE), "draft")
        self.assertTrue(draft.get("applied"))
        execution = self.data(self.get("/api/v14/execution", project=SAMPLE), "execution")
        self.assertFalse(execution.get("exists"), "fixture has no fabricated adaptive execution history")
        resume = self.data(self.get("/api/v14/resume", project=SAMPLE), "resume")
        self.assertIn("state", resume)

    def test_06_sessions_memory_tools(self):
        sessions = self.data(self.get("/api/v14/sessions", project=SAMPLE), "sessions")
        self.assertIsNotNone(sessions.get("sessions"))
        memory = self.data(self.get("/api/v14/memory", project=SAMPLE, q="", limit=30), "memory")
        self.assertIsNotNone(memory.get("count"))
        tools = self.data(self.get("/api/v14/tools", project=SAMPLE), "tools")
        self.assertGreaterEqual(len(tools.get("tools") or []), 5)
        self.assertEqual(len(tools.get("workflows") or []), 5)

    def test_07_v13_compatible_api(self):
        view = self.data(self.get("/api/project", project=SAMPLE), "project-view")
        self.assertTrue(view.get("steps"))
        tr = self.data(self.get("/api/test-results", project=SAMPLE), "test-results")
        self.assertEqual(tr.get("status"), "PASSED")
        self.assertIsNotNone(self.data(self.get("/api/run/status", project=SAMPLE), "run-status"))
        ev = self.data(self.get("/api/events", project=SAMPLE, limit=20), "events")
        self.assertTrue(ev.get("events"))

    def test_08_conversation_to_plan(self):
        chat = self.data(self.post("/api/v14", {
            "action": "chat",
            "text": "写一个 Python 脚本 report_urls.py，读取 urls.txt 每行一个地址，"
                    "输出去重后的域名统计到 results/domains.json。约束：只用标准库，不联网",
            "mode": "balanced",
            "name": TEST_PROJECT_NAME,
        }), "chat")
        self.assertTrue(chat.get("project"))
        self.assertTrue(chat.get("session_id"))
        self.assertIn("STEP-01", chat.get("reply") or "")

        rev = self.data(self.post("/api/v14", {
            "action": "revise", "project": chat["project"],
            "instruction": "改成深度模式", "session": chat.get("session_id"),
        }), "revise")
        self.assertTrue(rev.get("changes"))
        self.assertEqual(rev.get("mode"), "deep")

        from agenthub_test_support import owner_enable_test_workers
        project_path = DATA_ROOT / TEST_PROJECT
        owner_enable_test_workers(project_path, ["antigravity", "doubao"])

        applied = self.data(self.post("/api/v14", {
            "action": "apply", "project": chat["project"],
            "session": chat.get("session_id"), "mode": "deep",
        }), "apply")
        self.assertTrue(applied.get("steps"))
        self.assertTrue(applied.get("review_required"))

        home = self.data(self.get("/api/v14/home", project=chat["project"]), "home-new")
        self.assertTrue(any(a["kind"] == "RUN" for a in home["next"]))
        self.assertEqual(home["mode"]["id"], "deep")
        draft = self.data(self.get("/api/v14/draft", project=chat["project"]), "draft")
        self.assertTrue(draft.get("applied"))
        self.assertTrue(draft.get("steps") or draft.get("plan"))

    def test_09_error_branches(self):
        bad = self.post("/api/v14", {"action": "unknown-op", "project": SAMPLE})
        self.assertIs(bad.get("ok"), False)
        missing = self.get("/api/v14/home", project="projects/__not_exist__")
        self.assertIs(missing.get("ok"), False)
        self.assertFalse((DATA_ROOT / "projects" / "__not_exist__").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
