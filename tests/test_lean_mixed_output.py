"""Regression tests for combined test-runner output."""
from itertools import permutations
import unittest

from agenthub_orchestration.lean_check import compact


class MixedTests(unittest.TestCase):
    def test_pytest_failure_in_any_position(self):
        suites = ("Ran 2 tests in 0.2s\nOK (skipped=1)",
                  "100% tests passed, 0 tests failed out of 3",
                  "\x1b[31m=== 1 failed, 1 error, 1 passed in 0.3s ===\x1b[0m")
        for order in permutations(suites):
            with self.subTest(order=order):
                row = compact("\r\n".join(order), 0)
                self.assertEqual((row["status"], row["tests"], row["skipped"],
                                  row["failures"], row["errors"]), ("FAILED", 8, 1, 1, 1))

    def test_multiple_python_suites_counted_once(self):
        text = ("1 passed in 1s\nRan 1 test in 1s\nOK\n"
                "2 skipped, 2 passed in 1s\nRan 2 tests in 1s\nOK\n"
                "3 passed in 1s")
        row = compact(text, 0)
        self.assertEqual((row["status"], row["tests"], row["skipped"]), ("PASS", 11, 2))
        self.assertEqual(compact(text, 1)["status"], "FAILED")

    def test_interleaved_output(self):
        text = ("Ran 2 tests in 1s\n1 passed in 1s\n"
                "100% tests passed, 0 tests failed out of 3\n")
        self.assertEqual(compact(text, 0)["status"], "UNVERIFIED")
        row = compact(text + "FAILED (errors=2)", 0)
        self.assertEqual((row["status"], row["tests"], row["errors"]), ("FAILED", 6, 2))

    def test_all_skipped(self):
        text = "No tests were found!!!\nRan 1 test in 0s\nOK (skipped=1)\n2 xfailed in 1s"
        row = compact(text, 0)
        self.assertEqual((row["status"], row["tests"], row["skipped"]), ("NO_TESTS_RAN", 3, 3))

    def test_unverified_suite_not_masked(self):
        for suite in ("1 xpassed in 0s", "Ran 1 test in 0s"):
            row = compact(suite + "\nRan 1 test in 0s\nOK", 0)
            self.assertEqual(row["status"], "UNVERIFIED")
