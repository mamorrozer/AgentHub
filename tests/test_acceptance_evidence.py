import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from scripts.run_acceptance_tests import suite_passed, test_counts as parse


class AcceptanceEvidence(unittest.TestCase):
    def test_snapshot_in_isolated_script_process(self):
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "clean"
            (repo / "scripts").mkdir(parents=True)
            shutil.copy(source / "scripts/run_acceptance_tests.py", repo / "scripts")
            shutil.copytree(source / "src/agenthub_runtime", repo / "src/agenthub_runtime",
                            ignore=shutil.ignore_patterns("__pycache__"))
            (repo / "VERSION.json").write_text("{}")
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "add", "-f", "."], cwd=repo, check=True, capture_output=True)
            script = """
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "scripts"))
import run_acceptance_tests as runner
before = sys.path.copy()
snapshot = runner.snapshot_source(Path.cwd().parent)
from agenthub_runtime import version
assert before == sys.path and version.APP_ROOT == Path.cwd().resolve()
identity = json.loads((snapshot["app"] / "VERSION.json").read_bytes())
assert identity["source_digest"] == version.source_digest(snapshot["app"])["sha256"]
"""
            subprocess.run([sys.executable, "-I", "-B", "-c", script], cwd=repo, check=True)
            self.assertEqual((repo / "VERSION.json").read_text(), "{}")

    def test_doctor_has_its_own_evidence_and_requires_clean_exit(self):
        good = dict(schema="agenthub.onboarding.doctor/1", environment="PASS",
                    checks=[dict(name="venv", status="PASS"), dict(name="first_run_config", status="WARN")])
        raw = json.dumps(good, indent=2)
        counts = parse(raw, "check")
        self.assertTrue(suite_passed(0, counts))
        self.assertNotIn("run", counts)
        self.assertFalse(suite_passed(1, counts))
        self.assertFalse(suite_passed(0, parse(raw, "python")))
        for bad in ["", "{}", "null", raw + raw, "Ran 1 test in 0s\nOK",
                    raw.replace("doctor/1", "doctor/2"), raw.replace("PASS", "FAIL", 1),
                    raw.replace("WARN", "FAIL"), raw.replace("PASS", "WARN"),
                    raw.replace("first_run_config", "venv"),
                    *[json.dumps(dict(good, checks=items)) for items in ([], [None], {}, [{}])]]:
            with self.subTest(bad=bad):
                self.assertFalse(suite_passed(0, parse(bad, "check")))

    def test_unittest_requires_a_positive_complete_result(self):
        for footer in ("", "OK (skipped=3)", "FAILED", "OK (unexpected successes=1)",
                       "OK (unknown=1)", "OK (skipped=1, skipped=1)", "OK\nRan 1 test in 0s\nOK"):
            with self.subTest(footer=footer):
                self.assertFalse(suite_passed(0,parse("Ran 3 tests in 0s\n\n"+footer,"python")))
        self.assertFalse(suite_passed(0,parse("Ran 0 tests in 0s\nOK","python")))
        self.assertFalse(suite_passed(0,parse('{"total":1,"passed":1,"failed":0}',"python")))
        row=parse("Ran 3 tests in 0s\r\n\r\nOK (skipped=1)\r\n","python")
        self.assertTrue(suite_passed(0,row))
        self.assertFalse(suite_passed(1,row))

    def test_adapter_and_json_evidence(self):
        for n in (0,1):
            footer=f"Total 21 | Passed {21-n} | Failed 0 | Errors {n} | Skipped 0"
            self.assertEqual(suite_passed(0,parse(footer,"antigravity")),not n)
        for total,passed,ok in [(2,1,False),(2,2,True),(1,True,False),(0,0,False)]:
            text=json.dumps(dict(total=total,passed=passed,failed=[]))
            self.assertEqual(suite_passed(0,parse(text,"af05")),ok)
        self.assertFalse(suite_passed(0,parse('{"total":1,"passed":1,"failed":0,"ok":false}',"af05")))

    def test_node_requires_all_counts(self):
        text="# tests 2\n# pass 1\n# fail 0\n# cancelled 0\n# skipped 1\n# todo 0\n"
        self.assertTrue(suite_passed(0,parse(text,"node")))
        for bad in (text*2,text.replace("pass 1","pass 2"),text.replace("cancelled 0","cancelled 1"),
                    text.replace("# todo 0","")):
            self.assertFalse(suite_passed(0,parse(bad,"node")))
