import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration.lean_check import compact, main


class LeanCheckTests(unittest.TestCase):
    def test_skips(self):
        row = compact("Ran 18 tests in 0.25s\n\nOK (skipped=2)", 0)
        self.assertEqual((row["status"], row["tests"], row["skipped"]), ("PASS", 18, 2))

    def test_empty(self):
        for text in ("Ran 0 tests in 0.0s\nOK", "Ran 1 test in 1s\nOK (skipped=1)", "3 skipped in 1s"):
            self.assertEqual(compact(text, 0)["status"], "NO_TESTS_RAN")

    def test_bad(self):
        row = compact("FAIL: foo\nAssertionError: oops\nRan 2 tests in 0s\nFAILED (failures=1, errors=1)", 1)
        self.assertEqual((row["failures"], row["errors"]), (1, 1))
        self.assertIn("AssertionError: oops", row["diagnostics"])

    def test_pytest(self):
        row = compact("=== 1 failed, 5 passed, 2 skipped, 1 error in 0.18s ===", 1)
        self.assertEqual((row["tests"], row["errors"], row["failures"], row["skipped"]), (9,1,1,2))

    def test_unittest_multiple_successful_suites(self):
        text = (
            "Ran 3 tests in 0.001s\n\nOK\n"
            "Ran 2 tests in 0.002s\n\nOK\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual((row["tests"], row["skipped"], row["failures"], row["errors"]), (5, 0, 0, 0))

    def test_unittest_masked_failure_with_zero_exit(self):
        text = (
            "Ran 2 tests in 0.001s\n\nOK\n"
            "Ran 4 tests in 0.002s\n\nFAILED (failures=1, errors=2)\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual((row["tests"], row["skipped"], row["failures"], row["errors"]), (6, 0, 1, 2))

    def test_unknown(self):
        self.assertEqual(compact("ok", 0)["status"], "EXIT_ZERO")
        self.assertEqual(compact("Ran 1 test in 1s", 0)["status"], "UNVERIFIED")
        self.assertEqual(compact("Ran 1 test in 1s\nOK", 1)["status"], "FAILED")

    def test_log(self):
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)):
            with contextlib.redirect_stdout(buf):
                rc = main(["--", sys.executable, "-c", "print('x'*9000);exit(3)"])
            row = json.loads(buf.getvalue())
            self.assertEqual(rc, 3)
            self.assertEqual(row["summary_chars"], len(buf.getvalue().strip()))
            self.assertEqual(Path(row["log"]).read_text().strip(), "x"*9000)
            self.assertLess(row["summary_chars"], 1000)
