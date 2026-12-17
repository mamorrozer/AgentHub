import unittest

from agenthub_orchestration.lean_check import compact


def ctest_skip(index, total, number, name="skip", tail="   0.00 sec"):
    return f"{index}/{total} Test #{number}: {name} .........***Skipped{tail}\n"


class LeanCheckCTestProgressTests(unittest.TestCase):
    def test_duplicate_progress_lines_count_each_index_and_number_once(self):
        text = (
            ctest_skip(1, 4, 1, "a")
            + ctest_skip(1, 4, 1, "a")
            + ctest_skip(1, 4, 1, "renamed")
            + ctest_skip(2, 4, 2, "b")
            + "3/4 Test #3: c ............................   Passed    0.01 sec\n"
            + ctest_skip(2, 4, 2, "b")
            + ctest_skip(4, 4, 4, "d")
            + "100% tests passed, 0 tests failed out of 4\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (4, 3, 0, 0),
        )

    def test_conflicting_duplicate_keys_are_rejected_without_reserving_keys(self):
        text = (
            ctest_skip(1, 5, 2, "first")
            + ctest_skip(1, 5, 1, "index_busy")
            + ctest_skip(2, 5, 2, "number_busy")
            + ctest_skip(2, 5, 1, "both_free")
            + ctest_skip(3, 5, 3, "third")
            + "4/5 Test #4: ok ............................   Passed    0.01 sec\n"
            + "5/5 Test #5: ok2 ...........................   Passed    0.01 sec\n"
            + "100% tests passed, 0 tests failed out of 5\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (5, 3, 0, 0),
        )

    def test_invalid_index_or_test_number_is_ignored_without_occupying_keys(self):
        text = (
            ctest_skip(0, 4, 0, "both_invalid")
            + ctest_skip(0, 4, 1, "index_zero")
            + ctest_skip(5, 4, 2, "index_past_total")
            + ctest_skip(1, 4, 0, "number_zero")
            + ctest_skip(1, 4, 1, "valid_a")
            + ctest_skip(2, 4, 2, "valid_b")
            + "3/4 Test #3: ok ............................   Passed    0.01 sec\n"
            + "4/4 Test #4: ok2 ...........................   Passed    0.01 sec\n"
            + "100% tests passed, 0 tests failed out of 4\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (4, 2, 0, 0),
        )

    def test_ctest_test_number_has_no_upper_bound_relative_to_total(self):
        text = (
            ctest_skip(1, 4, 9223372036854775808, "huge_one")
            + ctest_skip(2, 4, 999999999999999999999999999999999999, "huge_two")
            + ctest_skip(3, 4, "9" * 6000, "huge_three")
            + "4/4 Test #4: ok ............................   Passed    0.01 sec\n"
            + "75% tests passed, 1 tests failed out of 4\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (4, 3, 1, 0),
        )

    def test_only_progress_matching_summary_denominator_is_counted(self):
        text = (
            ctest_skip(1, 3, 1, "wrong_total_a")
            + ctest_skip(2, 3, 2, "wrong_total_b")
            + ctest_skip(1, 2, 10, "matching")
            + "2/2 Test #11: ok ...........................   Passed    0.01 sec\n"
            + "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (2, 1, 0, 0),
        )

    def test_missing_summary_discards_previous_segment_residue_for_next_summary(self):
        text = (
            ctest_skip(1, 3, 1, "lost_summary_a")
            + ctest_skip(2, 3, 2, "lost_summary_b")
            + ctest_skip(1, 2, 10, "new_segment")
            + "2/2 Test #11: ok ...........................   Passed    0.01 sec\n"
            + "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (2, 1, 0, 0),
        )

    def test_no_tests_summary_and_new_segment_clear_residual_progress(self):
        text = (
            ctest_skip(1, 1, 1, "before_no_tests")
            + "No tests were found!!!\n"
            + ctest_skip(1, 1, 1, "after_no_tests")
            + "100% tests passed, 0 tests failed out of 1\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "NO_TESTS_RAN")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (1, 1, 0, 0),
        )

        segments = (
            ctest_skip(1, 2, 1, "first_a")
            + ctest_skip(1, 2, 1, "first_dup")
            + "2/2 Test #2: ok ............................   Passed    0.01 sec\n"
            + "100% tests passed, 0 tests failed out of 2\n"
            + ctest_skip(1, 2, 1, "second_a")
            + "2/2 Test #2: ok ............................   Passed    0.01 sec\n"
            + "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(segments, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (4, 2, 0, 0),
        )

    def test_parallel_filtered_numbering_with_conflicts_and_duplicates(self):
        text = (
            ctest_skip(2, 3, 9, "gamma")
            + ctest_skip(1, 3, 4, "alpha")
            + ctest_skip(2, 3, 9, "gamma_dup")
            + ctest_skip(1, 3, 12, "alpha_index_busy")
            + ctest_skip(3, 3, 9, "gamma_number_busy")
            + "3/3 Test #3: ok ............................   Passed    0.01 sec\n"
            + "100% tests passed, 0 tests failed out of 3\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (3, 2, 0, 0),
        )

    def test_mixed_framework_summaries_keep_counters_in_either_order(self):
        ctest = (
            ctest_skip(1, 3, 1, "skip")
            + "2/3 Test #2: ok ............................   Passed    0.01 sec\n"
            + "3/3 Test #3: ok2 ...........................   Passed    0.01 sec\n"
            + "100% tests passed, 0 tests failed out of 3\n"
        )
        pytest = "=== 2 passed, 1 failed in 0.01s ===\n"
        unittest_text = "Ran 2 tests in 0.02s\n\nOK (skipped=1)\n"
        for text in (
            ctest + pytest + unittest_text,
            pytest + unittest_text + ctest,
            unittest_text + ctest + pytest,
        ):
            row = compact(text, 0)
            self.assertEqual(row["status"], "FAILED", text)
            self.assertEqual(
                (row["tests"], row["skipped"], row["failures"], row["errors"]),
                (8, 2, 1, 0),
                text,
            )

    def test_zero_exit_code_still_reports_failed_ctest_counters(self):
        text = (
            ctest_skip(1, 2, 1, "skip")
            + "2/2 Test #2: bad ...........................***Failed    0.03 sec\n"
            + "50% tests passed, 1 tests failed out of 2\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual(
            (row["exit_code"], row["tests"], row["skipped"], row["failures"], row["errors"]),
            (0, 2, 1, 1, 0),
        )

    def test_standard_whitespace_and_tail_variants_remain_supported(self):
        text = (
            "  1/4 Test #1: leading ***Skipped   0.00 sec   \n"
            + "2/4 Test #2: no_time ......... ***Skipped   \n"
            + "3/4 Test #3: malformed ............***Skipped   0.00 sec extra\n"
            + "4/4 Test #4: ok ............................   Passed    0.01 sec\n"
            + "100% tests passed, 0 tests failed out of 4\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (4, 2, 0, 0),
        )

    def test_long_progress_lines_are_processed_deterministically(self):
        long_valid = (
            "1/3 Test #1: " + "." * 20000 + " " * 5000
            + "***Skipped   0.00 sec\n"
        )
        long_no_flag = "2/3 Test #2: " + "." * 3000 + " " * 300 + "x\n"
        long_spaces = "3/3 Test #3: " + " " * 300 + "x\n"
        text = (
            long_valid
            + long_no_flag
            + long_spaces
            + "100% tests passed, 0 tests failed out of 3\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (3, 1, 0, 0),
        )


if __name__ == "__main__":
    unittest.main()