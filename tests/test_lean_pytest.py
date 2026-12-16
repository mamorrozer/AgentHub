import unittest

from agenthub_orchestration.lean_check import compact


class PytestMultiSummaryTests(unittest.TestCase):
    def test_multiple_successful_summaries_sum_counts(self):
        text = (
            "=== 2 passed, 1 skipped in 0.10s ===\n"
            "=== 3 passed, 1 xfailed, 1 warning in 0.20s ===\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual((row["tests"], row["skipped"], row["failures"], row["errors"]), (7, 2, 0, 0))

    def test_failure_masked_by_later_success_and_zero_exit(self):
        text = (
            "=== 1 failed, 2 passed in 0.10s ===\n"
            "=== 4 passed in 0.20s ===\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual((row["tests"], row["skipped"], row["failures"], row["errors"]), (7, 0, 1, 0))

    def test_error_masked_by_later_success_and_zero_exit(self):
        for first in (
            "=== 1 error, 2 passed in 0.10s ===",
            "=== 1 error in 0.10s ===",
            "=== 2 errors in 0.10s ===",
        ):
            with self.subTest(first=first):
                row = compact(first + "\n=== 3 passed in 0.20s ===\n", 0)
                self.assertEqual(row["status"], "FAILED")
                expected_errors = 2 if "2 errors" in first else 1
                self.assertEqual(row["errors"], expected_errors)
                expected_tests = (2 if "passed" in first else 0) + expected_errors + 3
                self.assertEqual(row["tests"], expected_tests)

    def test_nonzero_exit_with_only_passing_summaries(self):
        text = (
            "=== 2 passed in 0.10s ===\n"
            "=== 1 passed, 1 skipped in 0.20s ===\n"
        )
        row = compact(text, 1)
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual((row["tests"], row["skipped"], row["failures"], row["errors"]), (4, 1, 0, 0))

    def test_success_plus_no_tests_still_passes(self):
        text = (
            "=== no tests ran in 0.01s ===\n"
            "=== 2 passed in 0.10s ===\n"
            "=== no tests ran in 0.02s ===\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual((row["tests"], row["skipped"], row["failures"], row["errors"]), (2, 0, 0, 0))

    def test_all_skipped_has_no_tests(self):
        text = (
            "=== 2 skipped in 0.10s ===\n"
            "=== 1 skipped, 1 xfailed in 0.20s ===\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "NO_TESTS_RAN")
        self.assertEqual((row["tests"], row["skipped"], row["failures"], row["errors"]), (4, 4, 0, 0))

    def test_all_empty_has_no_tests(self):
        text = (
            "=== no tests ran in 0.01s ===\n"
            "=== no tests ran in 0.02s ===\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "NO_TESTS_RAN")
        self.assertEqual((row["tests"], row["skipped"], row["failures"], row["errors"]), (0, 0, 0, 0))

    def test_masked_failure_before_empty_still_fails(self):
        text = (
            "=== 1 failed in 0.10s ===\n"
            "=== no tests ran in 0.02s ===\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual((row["tests"], row["failures"]), (1, 1))

    def test_xpassed_alone_keeps_unverified_semantics(self):
        text = (
            "=== 1 xpassed in 0.10s ===\n"
            "=== 1 xpassed, 1 skipped in 0.20s ===\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "UNVERIFIED")
        self.assertEqual((row["tests"], row["skipped"]), (3, 1))

    def test_unknown_and_single_and_unittest_unchanged(self):
        self.assertEqual(compact("ok", 0)["status"], "EXIT_ZERO")
        self.assertEqual(compact("ok", 2)["status"], "FAILED")
        single = compact("=== 1 failed, 5 passed, 2 skipped, 1 error in 0.18s ===", 1)
        self.assertEqual(
            (single["tests"], single["skipped"], single["failures"], single["errors"]),
            (9, 2, 1, 1),
        )
        suites = compact("Ran 3 tests in 0.1s\n\nOK\nRan 2 tests in 0.2s\n\nOK (skipped=1)\n", 0)
        self.assertEqual((suites["status"], suites["tests"], suites["skipped"]), ("PASS", 5, 1))


if __name__ == "__main__":
    unittest.main()