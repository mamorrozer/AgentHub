"""Real Git worktrees, real local regression, offline Worker boundary."""
import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from agenthub_workers import agenthub_mcp as mcp, provider_cli, trust_policy
from l01 import bridge, delivery, runtime_probe
from tests.test_v060_cost_router import _setup_trusted_env, _provision_trust, _git


class ParallelTests(unittest.TestCase):
    def setUp(self):
        from tests.b02_owner import bind_owner
        self.enterContext(bind_owner())
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp).resolve()
        data, trusted, repo, exe, sha, discover = _setup_trusted_env(self.root)
        self.repo = repo
        _git(repo, "restore", "src/main.py")
        self.enterContext(patch.dict(os.environ, AGENTHUB_DATA_ROOT_MODE="test",
                                     AGENTHUB_TEST_DATA_ROOT=str(data)))
        self.enterContext(patch("agenthub_data_root.resolve", return_value=data))
        self.enterContext(patch("agenthub_workers.host_trust._resolve_data_root", return_value=data))
        self.enterContext(patch.object(provider_cli, "_discover_antigravity_readonly", return_value=discover))
        self.enterContext(patch.object(provider_cli, "get_provider_override",
                                       return_value=dict(executable=str(exe), executable_sha256=sha)))
        self.enterContext(patch.object(runtime_probe, "valid", return_value=True))
        _provision_trust(data)
        trust_policy.add_trust_root(trusted, providers=["antigravity-cli"], daily_auto_limit=2, data_root=data)
        self.barrier = threading.Barrier(2, timeout=10)
        self.mode = "normal"
        self.send = self.enterContext(patch.object(bridge, "execute_step", side_effect=self.worker))
        self.args = dict(project=str(repo), dry_run=False, tasks=[
            dict(prompt="Implement answer", expected_artifacts=["answer.py"], inputs=["src/main.py"]),
            dict(prompt="Check answer", expected_artifacts=["test_answer.py"], task_kind="add_tests"),
        ], regression_command=["python", "-m", "unittest", "test_answer"])

    def worker(self, req, *, delivery_tree):
        from tests.b02_owner import receipt_fields
        self.assertEqual(Path(req["project"]), self.repo)
        self.barrier.wait()
        name, = req["expected_artifacts"]
        if self.mode == "failure" and name == "answer.py":
            return dict(**receipt_fields(req), status="BLOCKED", reason_code="DENIED")
        run = self.root / name
        (run / "outputs").mkdir(parents=True)
        value = 0 if self.mode == "red" else 42
        code = (f"value = {value}\n" if name == "answer.py" else
                "import unittest, answer\nclass Check(unittest.TestCase):\n"
                "    def test_value(self): self.assertEqual(answer.value, 42)\n")
        if self.mode == "skip" and name == "test_answer.py":
            code = code.replace("class Check", "@unittest.skip('offline')\nclass Check")
        (run / "outputs" / name).write_text(code)
        result = delivery.publish(delivery_tree, run, [{"path": name}])
        self.assertTrue(result["ok"], result)
        if self.mode == "tamper":
            (delivery_tree / name).write_text("changed")
        return dict(**receipt_fields(req), status="RESULT_READY", artifacts=result["artifacts"],
                    reported_model=req["model"], actual_model_requests=1)

    def call(self):
        result = mcp.call_tool("ah_parallel_dispatch", self.args)["structuredContent"]
        self.assertFalse(list(self.repo.glob(".ah-parallel-*")))
        self.assertFalse((self.repo / "answer.py").exists())
        if result.get("status") != "CANDIDATE_READY":
            self.assertFalse(self.git("branch", "--list", "agenthub/*"))
        return result

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def test_concurrent_merge(self):
        original = self.git("rev-parse", "HEAD")
        result = self.call()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["model_requests"], 2)
        self.assertEqual(self.git("rev-parse", "HEAD"), original)
        self.assertEqual(self.git("show", result["branch"] + ":answer.py"), "value = 42")
        self.assertEqual(json.loads(Path(result["report"]).read_text())["commit"], result["commit"])
        self.assertEqual(self.git("worktree", "list", "--porcelain").count("worktree "), 1)

    def test_default_dry_and_rejections(self):
        self.args.pop("dry_run")
        result = self.call()
        self.assertEqual(result.get("status"), "DRY_RUN", result)
        self.args["dry_run"] = False
        self.args["tasks"][1]["expected_artifacts"] = ["Answer.py"]
        self.assertEqual(self.call()["reason_code"], "OVERLAPPING_OUTPUTS")
        self.args["regression_command"] = ["python", "-c", "print(1)"]
        self.assertEqual(self.call()["reason_code"], "TEST_COMMAND_REQUIRED")
        (self.repo / "src/main.py").write_text("dirty")
        self.assertEqual(self.call()["reason_code"], "HEAD_CHANGED_OR_TRACKED_CHANGES")
        self.send.assert_not_called()

    def test_empty_regression(self):
        self.mode = "skip"
        self.assertEqual(self.call()["reason_code"], "NO_EXECUTED_TESTS")

    def test_bad_hash(self):
        self.mode = "tamper"
        self.assertEqual(self.call()["reason_code"], "ARTIFACT_HASH_MISMATCH")

    def test_regression_failure(self):
        self.mode = "red"
        self.assertEqual(self.call()["reason_code"], "REGRESSION_FAILED")

    def test_worker_failure(self):
        self.mode = "failure"
        self.assertEqual(self.call()["reason_code"], "WORKER_FAILED")
