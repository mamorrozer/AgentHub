"""Native handoff with a synthetic editor and a disposable project."""
import json
import sys
import unittest
from unittest.mock import patch

from tests import test_lean_apply as fixture


class Runtime(unittest.TestCase):
    def setUp(self):
        self.case = fixture.Apply()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def test_reject_other_python_before_writing(self):
        with patch.object(fixture.apply, "_write", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "interpreter"):
                self.case.handoff([str(self.case.root/"other"/"python.exe"), "-V"])
        self.assertFalse(list(self.case.folder.glob("apply-*.json")))

    def test_bare_aliases_share_the_explicit_command_receipt(self):
        for name in ("python", "python.exe", sys.executable):
            with patch.object(fixture.apply, "_run", wraps=fixture.apply._run) as run:
                row = self.case.handoff([name, *fixture.GOOD[1:]])
                if name == "python":
                    self.assertEqual(row["status"], "APPLIED", row)
                    self.assertEqual(run.call_args.args[0], fixture.GOOD)
                else:
                    self.assertEqual(row["status"], "ALREADY_APPLIED", row)

    def test_runtime_drift_and_legacy(self):
        from agenthub_orchestration import lean_runtime
        job = json.loads((self.case.folder/"request.json").read_bytes())["job"]
        for field in ("version", "base_prefix", "executable"):
            with patch.dict(job["python_runtime"], {field: "other"}):
                with self.assertRaisesRegex(ValueError, "interpreter"):
                    lean_runtime.validate(job)
        del job["python_runtime"]
        self.assertEqual(lean_runtime.retest(job, ["python"]), ["python"])

    def test_probe_failure_blocks_apply_but_custom_scripts_are_preserved(self):
        from agenthub_orchestration import lean_runtime
        job = json.loads((self.case.folder/"request.json").read_bytes())["job"]
        script = ["run-tests.cmd", "python"]
        self.assertEqual(lean_runtime.retest(job, script), script)
        with patch.object(lean_runtime.subprocess, "check_output", side_effect=OSError):
            with self.assertRaisesRegex(ValueError, "probe failed"):
                self.case.handoff()
        self.assertFalse(list(self.case.folder.glob("apply-*.json")))
