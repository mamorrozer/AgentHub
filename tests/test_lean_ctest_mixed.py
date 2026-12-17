import time
import unittest

from agenthub_orchestration.lean_check import compact


class LeanCheckCTestMixedTests(unittest.TestCase):
    def assertCounters(self, row, tests, skipped, failures, errors):
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (tests, skipped, failures, errors),
        )

    def test_passed_progress_between_unittest_run_and_ok_preserves_result(self):
        text = (
            "Ran 2 tests in 0.01s\n"
            "1/2 Test #1: alpha ..................   Passed    0.01 sec\n"
            "2/2 Test #2: beta ...................   Passed    0.02 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
            "\n"
            "OK\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertCounters(row, 4, 0, 0, 0)

    def test_skipped_progress_between_unittest_run_and_result_counts_both(self):
        text = (
            "Ran 2 tests in 0.01s\n"
            "1/2 Test #1: skip ...................***Skipped   0.00 sec\n"
            "2/2 Test #2: ok .....................   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
            "\n"
            "OK (skipped=1)\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertCounters(row, 4, 2, 0, 0)

    def test_missing_unittest_result_after_progress_is_not_pass(self):
        missing = (
            "Ran 2 tests in 0.01s\n"
            "1/1 Test #1: only ...................   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 1\n"
            "\n"
        )
        row = compact(missing, 0)
        self.assertEqual(row["status"], "UNVERIFIED")
        self.assertCounters(row, 3, 0, 0, 0)

        missing_before_next_run = (
            "Ran 2 tests in 0.01s\n"
            "1/1 Test #1: only ...................   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 1\n"
            "Ran 1 test in 0.01s\n"
            "\n"
            "OK\n"
        )
        row = compact(missing_before_next_run, 0)
        self.assertEqual(row["status"], "UNVERIFIED")
        self.assertCounters(row, 4, 0, 0, 0)

    def test_failed_unittest_result_after_progress_is_counted(self):
        text = (
            "Ran 2 tests in 0.01s\n"
            "1/2 Test #1: first ..................   Passed    0.01 sec\n"
            "2/2 Test #2: second .................   Passed    0.02 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
            "\n"
            "FAILED (failures=1, errors=1)\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertCounters(row, 4, 0, 1, 1)

    def test_ctest_failed_progress_line_is_not_a_failure_or_unittest_result(self):
        text = (
            "Ran 1 test in 0.01s\n"
            "1/1 Test #1: x ......................***Failed"
            "  Required regular expression not found. Regex=[x]   0.01 sec\n"
            "100% tests passed, 0 tests failed out of 1\n"
            "\n"
            "OK\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertCounters(row, 2, 0, 0, 0)

    def test_timeout_and_not_run_progress_lines_do_not_disturb_unittest(self):
        text = (
            "Ran 2 tests in 0.01s\n"
            "1/1 Test #1: hang ...................***Timeout  10.00 sec\n"
            "2/2 Test #2: off ....................***Not Run (Disabled)   0.00 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
            "\n"
            "OK\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertCounters(row, 4, 0, 0, 0)

    def test_arbitrarily_long_test_numbers_and_leading_zeros_dedupe_exactly(self):
        huge_a = "1" + "0" * 5000
        huge_b = "1" + "0" * 4999 + "1"
        padded_a = "0" * 17 + huge_a
        text = (
            "1/3 Test #" + huge_a + ": a .........***Skipped   0.00 sec\n"
            "2/3 Test #" + huge_b + ": b .........***Skipped   0.00 sec\n"
            "3/3 Test #" + padded_a + ": c .......***Skipped   0.00 sec\n"
            "100% tests passed, 0 tests failed out of 3\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertCounters(row, 3, 2, 0, 0)

    def test_leading_zero_sequence_total_and_number_are_decimal_equivalent(self):
        text = (
            "01/04 Test #0007: a .................***Skipped   0.00 sec\n"
            "2/04 Test #7: b .....................***Skipped   0.00 sec\n"
            "03/04 Test #0008: c .................***Skipped   0.00 sec\n"
            "4/04 Test #9: d .....................   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 04\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertCounters(row, 4, 2, 0, 0)

        zeroes = (
            "1/2 Test #000: bad ..................***Skipped   0.00 sec\n"
            "2/2 Test #0001: good ................***Skipped   0.00 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(zeroes, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertCounters(row, 2, 1, 0, 0)

    def test_long_padding_progress_line_does_not_stall_pending_unittest(self):
        long_name = "1/2 Test #1: " + "a " * 30000 + "x\n"
        long_time = "2/2 Test #2: ok " + "9" * 40000 + " sec\n"
        text = (
            "Ran 1 test in 0.01s\n"
            + long_name
            + long_time
            + "100% tests passed, 0 tests failed out of 2\n"
            "\n"
            "OK\n"
        )
        started = time.monotonic()
        row = compact(text, 0)
        elapsed = time.monotonic() - started
        self.assertEqual(row["status"], "PASS")
        self.assertCounters(row, 3, 0, 0, 0)
        self.assertLess(elapsed, 1.5)

    def test_three_framework_summaries_in_both_orders_with_zero_exit(self):
        pytest_block = "=== 1 failed, 2 passed in 0.03s ===\n"
        unittest_block = (
            "Ran 3 tests in 0.01s\n"
            "1/2 Test #1: skip ...................***Skipped   0.00 sec\n"
            "2/2 Test #2: pass ...................   Passed    0.01 sec\n"
            "50% tests passed, 1 tests failed out of 2\n"
            "FAILED (failures=1, errors=2, skipped=1)\n"
        )
        for text in (
            pytest_block + unittest_block,
            unittest_block + pytest_block,
        ):
            row = compact(text, 0)
            self.assertEqual(row["status"], "FAILED")
            self.assertCounters(row, 8, 2, 3, 2)

    def test_outer_exit_zero_still_checks_zero_tests_and_skip_boundary(self):
        all_skipped = (
            "1/2 Test #1: a ......................***Skipped   0.00 sec\n"
            "2/2 Test #2: b ......................***Skipped   0.00 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(all_skipped, 0)
        self.assertEqual(row["status"], "NO_TESTS_RAN")
        self.assertCounters(row, 2, 2, 0, 0)

        zero_unittest = "Ran 0 tests in 0.00s\n\nOK\n"
        row = compact(zero_unittest, 0)
        self.assertEqual(row["status"], "NO_TESTS_RAN")
        self.assertCounters(row, 0, 0, 0, 0)

        not_ran_pytest = "=== no tests ran in 0.01s ===\n"
        row = compact(not_ran_pytest, 0)
        self.assertEqual(row["status"], "NO_TESTS_RAN")
        self.assertCounters(row, 0, 0, 0, 0)

        one_skipped = (
            "1/2 Test #1: a ......................***Skipped   0.00 sec\n"
            "2/2 Test #2: b ......................   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(one_skipped, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertCounters(row, 2, 1, 0, 0)

        one_skipped_one_failed = (
            "1/2 Test #1: a ......................***Skipped   0.00 sec\n"
            "2/2 Test #2: b ......................   Passed    0.01 sec\n"
            "50% tests passed, 1 tests failed out of 2\n"
        )
        row = compact(one_skipped_one_failed, 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertCounters(row, 2, 1, 1, 0)

    def test_counters_change_independently(self):
        base = (
            "1/3 Test #1: a ......................***Skipped   0.00 sec\n"
            "2/3 Test #2: b ......................   Passed    0.01 sec\n"
            "3/3 Test #3: c ......................   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 3\n"
            "=== 1 passed in 0.01s ===\n"
            "Ran 2 tests in 0.01s\n"
            "\n"
            "OK (skipped=1)\n"
        )
        row = compact(base, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertCounters(row, 6, 2, 0, 0)

        failed_ctest = (
            "1/3 Test #1: a ......................***Skipped   0.00 sec\n"
            "2/3 Test #2: b ......................   Passed    0.01 sec\n"
            "3/3 Test #3: c ......................   Passed    0.01 sec\n"
            "66% tests passed, 1 tests failed out of 3\n"
            "=== 1 passed in 0.01s ===\n"
            "Ran 2 tests in 0.01s\n"
            "\n"
            "OK (skipped=1)\n"
        )
        row = compact(failed_ctest, 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertCounters(row, 6, 2, 1, 0)

        failed_pytest = base.replace(
            "=== 1 passed in 0.01s ===", "=== 1 failed in 0.01s ===")
        row = compact(failed_pytest, 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertCounters(row, 6, 2, 1, 0)

        errors_unittest = base.replace(
            "OK (skipped=1)", "FAILED (errors=1, skipped=1)")
        row = compact(errors_unittest, 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertCounters(row, 6, 2, 0, 1)

    def test_ctest_state_is_retained_across_non_skipped_progress_lines(self):
        text = (
            "1/3 Test #1: a ......................***Skipped   0.00 sec\n"
            "2/3 Test #2: b ......................   Passed    0.01 sec\n"
            "3/3 Test #3: c ......................***Skipped   0.00 sec\n"
            "100% tests passed, 0 tests failed out of 3\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertCounters(row, 3, 2, 0, 0)


if __name__ == "__main__":
    unittest.main()