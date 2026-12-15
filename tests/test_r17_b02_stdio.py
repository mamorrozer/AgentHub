"""Black-box stdio Leader. No imports of MCP handlers or in-process tool calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


class StdioTests(unittest.TestCase):
    def setUp(self):
        from tests.test_r17_b01_runtime import RuntimeTests

        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, AGENTHUB_DATA_ROOT_MODE="test",
                                     AGENTHUB_TEST_DATA_ROOT=root, AH_TEST_MODE="ok"))
        os.environ.pop("AGENTHUB_DATA_DIR", None)
        fixture = RuntimeTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.project = fixture.project
        self.target = dict(project=str(self.project), provider="codex", model="gpt-6.1-sol")
        self.job = dict(self.target, from_git_diff=False, inputs=[], prompt="Write out.txt",
                        expected_artifacts=["out.txt"])

    def session(self, *calls):
        requests = [
            dict(id=1, method="initialize", params=dict(protocolVersion="2025-06-18",
                 capabilities={}, clientInfo=dict(name="fixture-leader", version="1"))),
            dict(method="notifications/initialized"),
            dict(id=2, method="tools/list"),
        ]
        for i, (name, args) in enumerate(calls, 3):
            requests.append(dict(id=i, method="tools/call", params=dict(name=name, arguments=args)))
        requests.append(dict(id=3 + len(calls), method="shutdown"))
        wire = "".join(json.dumps(dict(req, jsonrpc="2.0")) + "\n" for req in requests)
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "tests.b02_stdio_host"],
            cwd=Path(__file__).resolve().parents[1],
            env=dict(os.environ, B02_PROJECT=str(self.project)), input=wire,
            text=True, encoding="utf-8", capture_output=True, timeout=45)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        replies = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], list(range(1, len(requests))), proc.stderr)
        for reply in replies:
            self.assertEqual(reply["jsonrpc"], "2.0")
            self.assertNotIn("error", reply)
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-06-18")
        names = {tool["name"] for tool in replies[1]["result"]["tools"]}
        self.assertTrue({"ah_authorize_check", "ah_dispatch_task", "ah_parallel_dispatch",
                         "ah_task_status"} <= names)
        results = []
        for reply in replies[2:-1]:
            result = reply["result"]
            self.assertFalse(result.get("isError"), result)
            results.append(result["structuredContent"])
        return results

    def test_authorize_dry_run_and_denial_do_not_launch(self):
        auth, dry, denied = self.session(
            ("ah_authorize_check", dict(self.target, operation_kind="coding")),
            ("ah_dispatch_task", dict(self.job, dry_run=True)),
            ("ah_dispatch_task", dict(self.job, model="denied")))
        self.assertTrue(auth["authorized"], auth)
        self.assertEqual(dry["status"], "DRY_RUN", dry)
        self.assertEqual(denied["status"], "BLOCKED", denied)
        self.assertEqual(denied["reason_code"], "PERMISSION_DENIED", denied)
        self.assertEqual([r["model_requests"] for r in (auth, dry, denied)], [0, 0, 0])
        self.assertFalse((self.project / "out.txt").exists())

    def test_dispatch_and_reconnect_to_collect(self):
        from agenthub_orchestration import validate_result_contract

        result, = self.session(("ah_dispatch_task", self.job))
        self.assertEqual(result["status"], "RESULT_READY", result)
        contract = result["orchestration"]
        validate_result_contract(contract)
        self.assertTrue(contract["test_only"])
        self.assertEqual(contract["status"], result["status"])
        self.assertEqual(contract["identity"]["run_id"], result["run_id"])
        self.assertEqual(contract["evidence"][0]["path"], "out.txt")
        self.assertEqual((self.project / "out.txt").read_text(), "codex-synthetic-output\n")
        status, = self.session(("ah_task_status", {"run_id": result["run_id"]}))
        self.assertEqual(status["status"], result["status"], status)
        self.assertEqual(status["result"]["orchestration"], contract)
        self.assertEqual(status["model_requests"], 0)

    def test_parallel_dry_run_and_insufficient_budget(self):
        from agenthub_workers.parallel_dispatch import git

        git(self.project, "init")
        git(self.project, "commit", "--allow-empty", "--no-gpg-sign", "-m", "fixture")
        tasks = [dict(provider="codex", model="gpt-6.1-sol", prompt="write artifact",
                      expected_artifacts=[f"{i}.txt"]) for i in range(3)]
        batch = dict(project=str(self.project), regression_command=["python", "-m", "unittest"])
        dry, blocked = self.session(
            ("ah_parallel_dispatch", dict(batch, tasks=tasks[:2])),
            ("ah_parallel_dispatch", dict(batch, tasks=tasks, dry_run=False)))
        self.assertEqual(dry["status"], "DRY_RUN", dry)
        self.assertEqual(len(dry["workers"]), 2)
        self.assertEqual(blocked["status"], "BLOCKED", blocked)
        self.assertEqual(blocked["reason_code"], "INSUFFICIENT_DAILY_BUDGET", blocked)
        self.assertEqual(blocked["model_requests"], 0)
        self.assertFalse(any(self.project.glob("*.txt")))

    def test_local_first_fix_stops_before_launch(self):
        (self.project / "test_green.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n"
            "    def test_green(self):\n        self.assertTrue(True)\n", encoding="utf-8")
        result, = self.session(("ah_dispatch_task", dict(
            self.job, task_kind="targeted_fix", precheck_command="python -m unittest test_green")))
        self.assertEqual(result["status"], "SHORT_CIRCUITED", result)
        self.assertEqual(result["model_requests"], 0)
        self.assertFalse((self.project / "out.txt").exists())

    def test_lost_ack_is_uncertain_after_reconnect(self):
        with patch.dict(os.environ, B02_LOST_ACK="1"):
            result, = self.session(("ah_dispatch_task", self.job))
        self.assertEqual(result["status"], "UNCERTAIN", result)
        self.assertFalse(result["ok"])
        self.assertTrue((self.project / "out.txt").is_file())
        status, = self.session(("ah_task_status", {"run_id": result["run_id"]}))
        self.assertEqual(status["status"], "UNCERTAIN", status)
        self.assertFalse(status["result"]["orchestration"]["replay_allowed"])
        self.assertTrue(status["result"]["orchestration"]["reconcile_required"])

    def test_parallel_candidate_and_reconnect(self):
        from agenthub_workers.parallel_dispatch import git

        stub = self.project.parent / "stub_worker.py"
        stub.write_text(stub.read_text(encoding="utf-8").replace(
            'out = cwd / "out.txt"', 'out = cwd / ("b.txt" if "write-second" in sys.argv[-1] else "a.txt")'
        ), encoding="utf-8")
        git(self.project, "init")
        (self.project / "test_outputs.py").write_text(
            "import unittest, pathlib\nclass T(unittest.TestCase):\n"
            "    def test_pair(self):\n"
            "        for f in ['a.txt', 'b.txt']:\n"
            "            self.assertEqual(pathlib.Path(f).read_text().strip(), 'codex-synthetic-output')\n",
            encoding="utf-8")
        git(self.project, "add", "test_outputs.py")
        git(self.project, "commit", "--no-gpg-sign", "-m", "fixture")
        tasks = [dict(provider="codex", model="gpt-6.1-sol", prompt=prompt, expected_artifacts=[name])
                 for name, prompt in [("a.txt", "write-first"), ("b.txt", "write-second")]]
        result, = self.session(("ah_parallel_dispatch", dict(
            project=str(self.project), regression_command=["python", "-m", "unittest", "test_outputs"],
            tasks=tasks, dry_run=False)))
        self.assertEqual(result["status"], "CANDIDATE_READY", result)
        self.assertEqual(result["model_requests"], 0)
        self.assertFalse((self.project / "a.txt").exists())
        status, = self.session(("ah_task_status", {"run_id": result["run_id"]}))
        self.assertEqual(status["result"]["commit"], result["commit"])
        self.assertEqual(len(status["result"]["workers"]), 2)
