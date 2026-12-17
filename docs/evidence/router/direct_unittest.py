import json
import unittest

from agenthub_orchestration.lean_check import compact


PASS = "100% tests passed, 0 tests failed out of 4"
FAIL = "50% tests passed, 1 tests failed out of 2"
EMPTY = "No tests were found!!!"


class LeanCTestTests(unittest.TestCase):
    def test_decorated_summary(self):
        text = f"  \x1b[32m{PASS}\x1b[0m\t\r\nThe following tests did not run:\r\n  1 - foo (Skipped)"
        row = compact(text, 0)
        self.assertEqual((row["status"], row["tests"], row["skipped"]), ("PASS", 4, 0))
        self.assertEqual(row["raw_chars"], len(text))
        self.assertEqual(row["summary_chars"], len(json.dumps(row, separators=(",", ":"))))

    def test_multiple_summaries_and_masked_failure(self):
        row = compact("\n".join([FAIL, PASS, FAIL, EMPTY]), 0)
        self.assertEqual((row["status"], row["tests"], row["failures"]), ("FAILED", 8, 2))
        self.assertEqual(compact(PASS, 3)["status"], "FAILED")

    def test_empty(self):
        for text in (f" \x1b[31m{EMPTY}\x1b[0m \r\n", "0% tests passed, 0 tests failed out of 0",
                     f"{EMPTY}\nRan 0 tests in 0s\nOK\n{EMPTY}"):
            with self.subTest(text=text):
                row = compact(text, 0)
                self.assertEqual((row["status"], row["tests"]), ("NO_TESTS_RAN", 0))

    def test_before_between_and_after_unittest_suites(self):
        suite = "Ran 3 tests in 0.1s\nOK (skipped=1)"
        for parts in ([FAIL, suite, PASS, suite], [suite, PASS, suite, FAIL]):
            with self.subTest(parts=parts):
                row = compact("\n".join(parts), 0)
                self.assertEqual((row["status"], row["tests"], row["failures"], row["skipped"]),
                                 ("FAILED", 12, 1, 2))

    def test_mixed_pytest(self):
        row = compact(f"{PASS}\n=== 1 failed, 2 passed, 1 skipped, 1 error in 1s ===\n{FAIL}", 0)
        self.assertEqual((row["status"], row["tests"], row["failures"], row["skipped"], row["errors"]),
                         ("FAILED", 11, 2, 1, 1))
        self.assertEqual(compact(f"2 skipped in 1s\n{PASS}", 0)["status"], "PASS")

    def test_unverified_suite_stays_unverified(self):
        self.assertEqual(compact(f"{PASS}\nRan 1 test in 1s", 0)["status"], "UNVERIFIED")

    def test_only_whole_summary_lines(self):
        for text in (f"echo {PASS}", f"{FAIL} (example)", f"note: {EMPTY}", EMPTY + " extra"):
            with self.subTest(text=text):
                row = compact(text, 0)
                self.assertEqual((row["status"], row["tests"], row["diagnostics"]),
                                 ("EXIT_ZERO", None, [text]))
