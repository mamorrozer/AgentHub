import unittest

from agenthub_orchestration.lean_check import compact


SUMMARY_3 = "100% tests passed, 0 tests failed out of 3\n"


class LeanCheckCTestProgressTests(unittest.TestCase):
    def test_duplicate_skipped_progress_records_count_once(self):
        text = (
            "1/3 Test #1: alpha ....................***Skipped   0.00 sec\n"
            "1/3 Test #1: alpha ....................***Skipped   0.00 sec\n"
            "2/3 Test #2: beta .....................***Skipped   0.00 sec\n"
            "3/3 Test #3: gamma ....................   Passed    0.01 sec\n"
            + SUMMARY_3
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (3, 2, 0, 0),
        )

    def test_duplicate_sequence_or_test_number_is_counted_once(self):
        text = (
            "1/4 Test #1: a .......................***Skipped   0.00 sec\n"
            "1/4 Test #2: b .......................***Skipped   0.00 sec\n"
            "2/4 Test #1: d .......................***Skipped   0.00 sec\n"
            "3/4 Test #4: f .......................***Skipped   0.00 sec\n"
            "4/4 Test #5: g .......................   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 4\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (4, 2, 0, 0),
        )

    def test_invalid_progress_sequence_numbers_are_ignored(self):
        text = (
            "0/3 Test #1: zero ....................***Skipped   0.00 sec\n"
            "4/3 Test #2: high ....................***Skipped   0.00 sec\n"
            "2/3 Test #3: valid ...................***Skipped   0.00 sec\n"
            "1/3 Test #4: ok ......................   Passed    0.01 sec\n"
            "3/3 Test #5: ok2 .....................   Passed    0.01 sec\n"
            + SUMMARY_3
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (3, 1, 0, 0),
        )

    def test_invalid_test_number_is_ignored_and_large_test_number_is_allowed(self):
        text = (
            "1/2 Test #0: bad .....................***Skipped   0.00 sec\n"
            "2/2 Test #999: good ..................***Skipped   0.00 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (2, 1, 0, 0),
        )

    def test_invalid_records_do_not_reserve_valid_sequence_or_number(self):
        text = (
            "0/3 Test #5: bad_seq .................***Skipped   0.00 sec\n"
            "4/3 Test #5: bad_seq2 ................***Skipped   0.00 sec\n"
            "1/3 Test #5: valid ...................***Skipped   0.00 sec\n"
            "2/3 Test #6: ok ......................   Passed    0.01 sec\n"
            "3/3 Test #7: ok2 .....................   Passed    0.01 sec\n"
            + SUMMARY_3
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (3, 1, 0, 0),
        )

    def test_skipped_progress_must_match_summary_total(self):
        mismatch = (
            "1/3 Test #1: skip ....................***Skipped   0.00 sec\n"
            "2/3 Test #2: ok ......................   Passed    0.01 sec\n"
            "3/3 Test #3: ok2 .....................   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 4\n"
        )
        row = compact(mismatch, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (4, 0, 0, 0),
        )

        mixed = (
            "1/2 Test #1: stale ...................***Skipped   0.00 sec\n"
            "1/3 Test #2: current .................***Skipped   0.00 sec\n"
            "2/3 Test #3: ok ......................   Passed    0.01 sec\n"
            "3/3 Test #4: ok2 .....................   Passed    0.01 sec\n"
            + SUMMARY_3
        )
        row = compact(mixed, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (3, 1, 0, 0),
        )

    def test_missing_progress_lines_with_matching_total_are_still_valid(self):
        text = (
            "1/3 Test #1: first ...................***Skipped   0.00 sec\n"
            "3/3 Test #3: third ...................***Skipped   0.00 sec\n"
            + SUMMARY_3
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (3, 2, 0, 0),
        )

    def test_parallel_and_filtered_numbers_deduplicate_within_segment_only(self):
        text = (
            "2/3 Test #20: gamma ..................***Skipped   0.00 sec\n"
            "1/3 Test #11: alpha ..................***Skipped   0.02 sec\n"
            "2/3 Test #20: gamma ..................***Skipped   0.00 sec\n"
            "3/3 Test #30: beta ...................   Passed    0.01 sec\n"
            + SUMMARY_3
            +
            "1/2 Test #11: later ..................***Skipped   0.00 sec\n"
            "2/2 Test #20: later_ok ...............   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (5, 3, 0, 0),
        )

    def test_segment_reset_on_no_tests_and_failed_counter_independence(self):
        text = (
            "1/4 Test #1: dup .....................***Skipped   0.00 sec\n"
            "1/4 Test #1: dup .....................***Skipped   0.00 sec\n"
            "2/4 Test #3: broken ..................***Failed    0.03 sec\n"
            "3/4 Test #4: ok ......................   Passed    0.01 sec\n"
            "4/4 Test #5: ok2 .....................   Passed    0.01 sec\n"
            "75% tests passed, 1 tests failed out of 4\n"
            "No tests were found!!!\n"
            "1/2 Test #1: later ...................***Skipped   0.00 sec\n"
            "2/2 Test #2: later_ok ................   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (6, 2, 1, 0),
        )

    def test_zero_test_segment_and_summary_total_are_preserved(self):
        row = compact("No tests were found!!!\n", 0)
        self.assertEqual(row["status"], "NO_TESTS_RAN")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (0, 0, 0, 0),
        )

        only_bad = (
            "1/0 Test #1: invalid .................***Skipped   0.00 sec\n"
            "100% tests passed, 0 tests failed out of 0\n"
        )
        row = compact(only_bad, 0)
        self.assertEqual(row["status"], "NO_TESTS_RAN")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (0, 0, 0, 0),
        )

    def test_mixed_framework_summaries_in_either_order_and_zero_exit(self):
        ctest_block = (
            "1/2 Test #1: skip ....................***Skipped   0.00 sec\n"
            "1/2 Test #1: skip ....................***Skipped   0.00 sec\n"
            "2/2 Test #2: ok ......................   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
        )
        failed_first = (
            "=== 1 failed, 1 passed in 0.02s ===\n"
            "Ran 2 tests in 0.01s\n\n"
            "FAILED (failures=1)\n"
            + ctest_block
        )
        row = compact(failed_first, 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (6, 1, 2, 0),
        )

        failed_last = (
            ctest_block
            + "=== 1 failed, 1 passed in 0.02s ===\n"
            "Ran 2 tests in 0.01s\n\n"
            "FAILED (failures=1)\n"
        )
        row = compact(failed_last, 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (6, 1, 2, 0),
        )

    def test_long_progress_lines_are_parsed_linearly(self):
        long_skip = (
            "1/2 Test #1: long " + "." * 30000
            + "***Skipped   0.00 sec\n"
        )
        long_noise = (
            "1/2 Test #1: noise " + "." * 8000 + "NotSkipped\n"
        )
        long_spaces = (
            "1/2 Test #1: noise " + " " * 8000 + "NotSkipped\n"
        )
        text = (
            long_noise
            + long_skip
            + long_spaces
            + "2/2 Test #2: ok ......................   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (2, 1, 0, 0),
        )

    def test_progress_line_format_and_suffix_strictness_are_preserved(self):
        samples = (
            "prefix 1/1 Test #1: x .....................***Skipped   0.00 sec\n",
            "1/1 Test #1: x .....................***Skipped   0.00 sec suffix\n",
            "1/1 Test #1: x .....................***Skipped0.00 sec\n",
            "1/1 Test #1: x .....................   Passed    0.01 sec\n",
        )
        for line in samples:
            row = compact(
                line + "100% tests passed, 0 tests failed out of 1\n", 0)
            self.assertEqual(row["status"], "PASS", line)
            self.assertEqual((row["tests"], row["skipped"]), (1, 0), line)

        for line in (
            "1/2 Test #1: x .....................***Skipped\n",
            "1/2 Test #1: x .....................***Skipped 10 sec\n",
            "1/2 Test #1: x .....................***Skipped   0.00 sec   \n",
        ):
            row = compact(
                line
                + "2/2 Test #2: ok ....................   Passed    0.01 sec\n"
                + "100% tests passed, 0 tests failed out of 2\n", 0)
            self.assertEqual(row["status"], "PASS", line)
            self.assertEqual((row["tests"], row["skipped"]), (2, 1), line)


if __name__ == "__main__":
    unittest.main()