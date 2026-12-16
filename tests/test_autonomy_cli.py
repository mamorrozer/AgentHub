"""End-to-end acceptance through an isolated CPython process."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from tests.e05_harness import ROOT


class LocalGoalTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.temp / "src-repo"
        self.repo.mkdir()
        self.out = self.temp / "fix.zip"
        self.source = self.repo / "range_check.py"
        self.source.write_bytes(b"def inside(n):\n    return n > 1 and n < 4\n")
        (self.repo / "test_range_check.py").write_bytes(
            b"from range_check import inside\n"
            b"assert inside(0) == False\nassert inside(1) == True\n"
            b"assert inside(2) == True\nassert inside(3) == True\n"
            b"assert inside(4) == True\nassert inside(5) == False\n")

    def run_cli(self, goal):
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT), str(ROOT / "src")]))
        result = subprocess.run([sys.executable, "-P", "-B", "-m", "agenthub_orchestration.autonomy",
                                 goal, "--out", self.out], cwd=self.repo, env=env, text=True,
                                capture_output=True, timeout=60)
        self.assertTrue(result.stdout.strip(), result.stderr)
        return result.returncode, json.loads(result.stdout)

    def test_discover_repair_and_review_without_executing_project(self):
        flag = self.temp / "imported"
        (self.repo/"sitecustomize.py").write_text(f"open({str(flag)!r},'w').close()")
        original = {p.name:p.read_bytes() for p in self.repo.iterdir()}
        rc, result = self.run_cli("修正 range_check.py 的边界错误")
        self.assertEqual(rc, 0, result)
        self.assertTrue(result["verified"])
        self.assertEqual(result["provider_requests"], 0)
        self.assertEqual(result["changed"], ["range_check.py"])
        self.assertEqual(result["reassigned"], ["range_check.py"])
        self.assertFalse(flag.exists())
        self.assertEqual({p.name:p.read_bytes() for p in self.repo.iterdir()}, original)
        with ZipFile(self.out) as z:
            self.assertNotIn(b"sitecustomize", z.read("artifacts/certify/changes.patch"))
            with ZipFile(io.BytesIO(z.read("artifacts/certify/candidate.zip"))) as files:
                expected = b"def inside(n):\n    return n >= 1 and n <= 4\n"
                self.assertEqual(files.read("range_check.py"), expected)
                self.assertEqual(files.read("test_range_check.py"), original["test_range_check.py"])
        before = self.out.read_bytes()
        self.assertNotEqual(self.run_cli("fix failing tests")[0], 0)
        self.assertEqual(self.out.read_bytes(), before)

    def test_unknown_goal_returns_only_plan(self):
        rc, result = self.run_cli("describe range_check.py")
        self.assertEqual(rc, 2)
        self.assertEqual(result["mode"], "PLAN_ONLY")
        self.assertEqual(result["plan"]["inventory"]["selected"], ["range_check.py"])
        self.assertFalse(result["verified"])
        self.assertFalse(self.out.exists())

    def test_reject_executable_module_side_effect(self):
        flag = self.temp / "executed"
        self.source.write_text(f"open({str(flag)!r},'w').close()\n" + self.source.read_text())
        rc, result = self.run_cli("fix failing tests")
        self.assertNotEqual(rc, 0)
        self.assertFalse(result["verified"])
        self.assertFalse(flag.exists())
        self.assertFalse(self.out.exists())

    def test_copy_must_match_planner_even_if_checkout_was_restored(self):
        from agenthub_orchestration.repo_execution import compile_repair
        from n02.protocol import DraftError
        import hashlib

        goal = "fix failing tests"
        snapshot = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in self.repo.iterdir()}
        plan = compile_repair(self.repo, goal)
        self.assertEqual(compile_repair(self.repo, goal, expected_hashes=snapshot), plan)
        snapshot[self.source.name] = hashlib.sha256(b"different").hexdigest()
        with self.assertRaises(DraftError) as err:
            compile_repair(self.repo, goal, expected_hashes=snapshot)
        self.assertEqual(err.exception.code, "SOURCE_CHANGED")
