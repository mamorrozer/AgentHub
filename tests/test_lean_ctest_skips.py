import unittest

from agenthub_orchestration.lean_check import compact


class LeanCheckCTestSkipsTests(unittest.TestCase):
    def test_partial_skipped_progress_is_counted_without_changing_other_counters(self):
        text = (
            "    Start 1: ok\n"
            "1/3 Test #1: ok ...........................   Passed    0.01 sec\n"
            "    Start 2: skip\n"
            "2/3 Test #2: skip .........................***Skipped   0.00 sec\n"
            "    Start 3: ok2\n"
            "3/3 Test #3: ok2 ..........................   Passed    0.02 sec\n"
            "\n"
            "100% tests passed, 0 tests failed out of 3\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (3, 1, 0, 0),
        )

    def test_skipped_and_failed_are_independent_counters(self):
        text = (
            "1/3 Test #1: ok ...........................   Passed    0.01 sec\n"
            "2/3 Test #2: skip .........................***Skipped   0.00 sec\n"
            "3/3 Test #3: broken .......................***Failed    0.03 sec\n"
            "67% tests passed, 1 tests failed out of 3\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (3, 1, 1, 0),
        )

    def test_all_tests_skipped_is_no_tests_ran(self):
        text = (
            "1/2 Test #1: skip_a .......................***Skipped   0.00 sec\n"
            "2/2 Test #2: skip_b .......................***Skipped   0.01 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "NO_TESTS_RAN")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (2, 2, 0, 0),
        )
        self.assertEqual(compact(text, 8)["status"], "FAILED")

    def test_parallel_progress_lines_with_arbitrary_test_numbers(self):
        text = (
            "    Start 9: gamma\n"
            "    Start 4: alpha\n"
            "2/3 Test #9: gamma .........................***Skipped   0.02 sec\n"
            "1/3 Test #4: alpha .........................   Passed    0.01 sec\n"
            "3/3 Test #12: beta .........................***Skipped   0.00 sec\n"
            "100% tests passed, 0 tests failed out of 3\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual((row["tests"], row["skipped"]), (3, 2))

    def test_filtered_ctest_counts_only_selected_progress_lines(self):
        text = (
            "    Start 11: selected_skip\n"
            "1/2 Test #11: selected_skip ................***Skipped   0.00 sec\n"
            "    Start 20: selected_pass\n"
            "2/2 Test #20: selected_pass ................   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual((row["tests"], row["skipped"]), (2, 1))

    def test_multiple_ctest_segments_use_their_own_progress_lines(self):
        text = (
            "    Start 1: skip_a\n"
            "1/4 Test #1: skip_a .......................***Skipped   0.00 sec\n"
            "2/4 Test #2: skip_b .......................***Skipped   0.00 sec\n"
            "3/4 Test #3: ok_a .........................   Passed    0.01 sec\n"
            "4/4 Test #4: ok_b .........................   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 4\n"
            "\n"
            "The following tests did not run:\n"
            "\t1 - skip_a (Skipped)\n"
            "\t2 - skip_b (Skipped)\n"
            "\n"
            "1/2 Test #1: skip_c .......................***Skipped   0.00 sec\n"
            "2/2 Test #2: ok_c .........................   Passed    0.02 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual((row["tests"], row["skipped"], row["failures"]), (6, 3, 0))

    def test_all_skipped_segment_does_not_hide_a_later_passing_segment(self):
        text = (
            "1/2 Test #1: skip_a .......................***Skipped   0.00 sec\n"
            "2/2 Test #2: skip_b .......................***Skipped   0.00 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
            "1/2 Test #1: ok_a .........................   Passed    0.01 sec\n"
            "2/2 Test #2: ok_b .........................   Passed    0.01 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual((row["tests"], row["skipped"]), (4, 2))

    def test_ctest_skips_mix_with_unittest_and_pytest(self):
        text = (
            "=== 2 passed, 1 skipped in 0.01s ===\n"
            "Ran 2 tests in 0.02s\n\n"
            "OK (skipped=1)\n"
            "1/3 Test #1: c_ok ..........................   Passed    0.01 sec\n"
            "2/3 Test #2: c_skip ........................***Skipped   0.00 sec\n"
            "3/3 Test #3: c_ok2 .........................   Passed    0.02 sec\n"
            "100% tests passed, 0 tests failed out of 3\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(
            (row["tests"], row["skipped"], row["failures"], row["errors"]),
            (8, 3, 0, 0),
        )

    def test_interleaved_framework_output_keeps_ctest_segment_ownership(self):
        text = (
            "1/2 Test #1: c_skip_a .....................***Skipped   0.00 sec\n"
            "=== 1 passed in 0.01s ===\n"
            "2/2 Test #2: c_skip_b .....................***Skipped   0.00 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual((row["tests"], row["skipped"]), (3, 2))

        reversed_order = (
            "=== 1 passed in 0.01s ===\n"
            "1/1 Test #1: c_skip .......................***Skipped   0.00 sec\n"
            "100% tests passed, 0 tests failed out of 1\n"
        )
        row = compact(reversed_order, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual((row["tests"], row["skipped"]), (2, 1))

    def test_summary_only_and_plain_skipped_tail_remain_compatible(self):
        summary_only = compact(
            "100% tests passed, 0 tests failed out of 3\n", 0)
        self.assertEqual(summary_only["status"], "PASS")
        self.assertEqual((summary_only["tests"], summary_only["skipped"]), (3, 0))

        plain_tail = compact(
            "The following tests did not run:\n"
            "\t2 - test_b (Skipped)\n"
            "100% tests passed, 0 tests failed out of 3\n", 0)
        self.assertEqual(plain_tail["status"], "PASS")
        self.assertEqual((plain_tail["tests"], plain_tail["skipped"]), (3, 0))

    def test_progress_skips_are_not_double_counted_from_ctest_tail_list(self):
        text = (
            "1/2 Test #1: ok ...........................   Passed    0.01 sec\n"
            "2/2 Test #2: skip .........................***Skipped   0.00 sec\n"
            "100% tests passed, 0 tests failed out of 2\n"
            "\n"
            "The following tests did not run:\n"
            "\t2 - skip (Skipped)\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual((row["tests"], row["skipped"]), (2, 1))

    def test_progress_skip_outside_a_summary_segment_is_not_counted(self):
        orphan = compact(
            "1/1 Test #1: orphan .......................***Skipped   0.00 sec\n",
            0,
        )
        self.assertEqual(orphan["status"], "EXIT_ZERO")
        self.assertEqual((orphan["tests"], orphan["skipped"]), (None, 0))

        after_summary = compact(
            "100% tests passed, 0 tests failed out of 2\n"
            "1/2 Test #1: stray ........................***Skipped   0.00 sec\n",
            0,
        )
        self.assertEqual(after_summary["status"], "PASS")
        self.assertEqual((after_summary["tests"], after_summary["skipped"]), (2, 0))

    def test_nonstandard_or_embedded_skipped_text_is_not_counted(self):
        samples = (
            "prefix 1/1 Test #1: x .....................***Skipped   0.00 sec\n",
            "1/1 Test #1: x .....................***Skipped   0.00 sec suffix\n",
            "1/1 Test #1: x .....................(Skipped)   0.00 sec\n",
            "1/1 Test #1: x .....................   Passed    0.01 sec\n",
        )
        for line in samples:
            text = line + "100% tests passed, 0 tests failed out of 1\n"
            row = compact(text, 0)
            self.assertEqual(row["status"], "PASS", line)
            self.assertEqual((row["tests"], row["skipped"]), (1, 0), line)


if __name__ == "__main__":
    unittest.main()