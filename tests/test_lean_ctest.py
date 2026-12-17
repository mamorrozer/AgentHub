import json
import unittest

from agenthub_orchestration.lean_check import compact


class LeanCheckCTestTests(unittest.TestCase):
    def test_ctest_success_is_recognized(self):
        row = compact("100% tests passed, 0 tests failed out of 3\n", 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual((row["tests"], row["skipped"], row["failures"], row["errors"]), (3, 0, 0, 0))

    def test_ctest_failure_cannot_be_masked_by_zero_exit(self):
        row = compact("67% tests passed, 1 tests failed out of 3\n", 0)
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual((row["tests"], row["failures"]), (3, 1))

    def test_ctest_failure_with_nonzero_exit(self):
        row = compact("67% tests passed, 1 tests failed out of 3\n", 2)
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual(row["exit_code"], 2)

    def test_ctest_no_tests_marker(self):
        self.assertEqual(compact("No tests were found!!!\n", 0)["status"], "NO_TESTS_RAN")
        row = compact("No tests were found!!!", 0)
        self.assertEqual((row["tests"], row["skipped"], row["failures"], row["errors"]), (0, 0, 0, 0))
        self.assertEqual(compact("No tests were found!!!\n", 1)["status"], "FAILED")

    def test_ctest_zero_out_of_zero(self):
        row = compact("0% tests passed, 0 tests failed out of 0\n", 0)
        self.assertEqual(row["status"], "NO_TESTS_RAN")
        self.assertEqual((row["tests"], row["failures"]), (0, 0))

    def test_ctest_whole_line_allows_whitespace_ansi_and_crlf(self):
        text = "\x1b[32m  \t100% tests \x1b[1mpassed\x1b[0m, 0 tests failed out of 2 \t\x1b[0m\r\n"
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(row["tests"], 2)

    def test_ctest_multiple_segments_are_summed(self):
        text = (
            "100% tests passed, 0 tests failed out of 2\n"
            "100% tests passed, 0 tests failed out of 3\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual((row["tests"], row["failures"]), (5, 0))

        failed = compact(
            "100% tests passed, 0 tests failed out of 2\n"
            "50% tests passed, 2 tests failed out of 4\n"
            "67% tests passed, 1 tests failed out of 3\n", 0)
        self.assertEqual(failed["status"], "FAILED")
        self.assertEqual((failed["tests"], failed["failures"]), (9, 3))

    def test_ctest_before_and_after_unittest_without_double_counting(self):
        before = compact(
            "100% tests passed, 0 tests failed out of 2\n"
            "Ran 3 tests in 0.01s\n\nOK\n", 0)
        self.assertEqual((before["status"], before["tests"]), ("PASS", 5))

        after = compact(
            "Ran 3 tests in 0.01s\n\nOK\n"
            "67% tests passed, 1 tests failed out of 2\n", 0)
        self.assertEqual(after["status"], "FAILED")
        self.assertEqual((after["tests"], after["failures"]), (5, 1))

        both = compact(
            "100% tests passed, 0 tests failed out of 2\n"
            "Ran 2 tests in 0.01s\n\nOK\n"
            "100% tests passed, 0 tests failed out of 3\n", 0)
        self.assertEqual((both["status"], both["tests"]), ("PASS", 7))

    def test_ctest_does_not_mask_unverified_nonempty_unittest(self):
        single = compact(
            "Ran 2 tests in 0.01s\n\n"
            "100% tests passed, 0 tests failed out of 3\n", 0)
        self.assertEqual(single["status"], "UNVERIFIED")
        self.assertEqual(single["tests"], 5)

        mixed = compact(
            "Ran 1 test in 0.01s\n\nOK\n"
            "Ran 2 tests in 0.02s\n\n"
            "100% tests passed, 0 tests failed out of 3\n", 0)
        self.assertEqual(mixed["status"], "UNVERIFIED")
        self.assertEqual(mixed["tests"], 6)

    def test_ctest_success_allows_empty_or_fully_skipped_remainder(self):
        empty_unittest = compact(
            "Ran 0 tests in 0.00s\n\nOK\n"
            "100% tests passed, 0 tests failed out of 3\n", 0)
        self.assertEqual((empty_unittest["status"], empty_unittest["tests"]), ("PASS", 3))

        skipped_unittest = compact(
            "Ran 2 tests in 0.01s\n\nOK (skipped=2)\n"
            "100% tests passed, 0 tests failed out of 3\n", 0)
        self.assertEqual(skipped_unittest["status"], "PASS")
        self.assertEqual((skipped_unittest["tests"], skipped_unittest["skipped"]), (5, 2))

        skipped_pytest = compact(
            "=== 2 skipped in 0.01s ===\n"
            "100% tests passed, 0 tests failed out of 3\n", 0)
        self.assertEqual(skipped_pytest["status"], "PASS")
        self.assertEqual((skipped_pytest["tests"], skipped_pytest["skipped"]), (5, 2))

        empty_ctest = compact(
            "No tests were found!!!\n"
            "100% tests passed, 0 tests failed out of 3\n", 0)
        self.assertEqual((empty_ctest["status"], empty_ctest["tests"]), ("PASS", 3))

    def test_ctest_mixed_with_pytest(self):
        success = compact(
            "=== 2 passed in 0.01s ===\n"
            "100% tests passed, 0 tests failed out of 3\n"
            "=== 1 passed in 0.02s ===\n", 0)
        self.assertEqual(success["status"], "PASS")
        self.assertEqual(success["tests"], 6)

        failed = compact(
            "=== 2 passed in 0.01s ===\n"
            "67% tests passed, 1 tests failed out of 3\n", 0)
        self.assertEqual(failed["status"], "FAILED")
        self.assertEqual((failed["tests"], failed["failures"]), (5, 1))

        pytest_failed = compact(
            "=== 1 failed, 2 passed in 0.01s ===\n"
            "100% tests passed, 0 tests failed out of 3\n", 0)
        self.assertEqual(pytest_failed["status"], "FAILED")
        self.assertEqual((pytest_failed["tests"], pytest_failed["failures"]), (6, 1))

    def test_ctest_all_zero_tests_is_no_tests_ran(self):
        row = compact(
            "No tests were found!!!\n"
            "Ran 0 tests in 0.00s\n\nOK\n", 0)
        self.assertEqual(row["status"], "NO_TESTS_RAN")
        self.assertEqual(row["tests"], 0)

        zero_and_skipped = compact(
            "0% tests passed, 0 tests failed out of 0\n"
            "=== 3 skipped in 0.01s ===\n", 0)
        self.assertEqual(zero_and_skipped["status"], "NO_TESTS_RAN")
        self.assertEqual((zero_and_skipped["tests"], zero_and_skipped["skipped"]), (3, 3))

    def test_ctest_does_not_match_non_whole_lines(self):
        samples = (
            "prefix 100% tests passed, 0 tests failed out of 3\n",
            "100% tests passed, 0 tests failed out of 3 suffix\n",
            "No tests were found!!! trailing\n",
            "prefix No tests were found!!!\n",
        )
        for text in samples:
            row = compact(text, 0)
            self.assertEqual(row["status"], "EXIT_ZERO", text)
            self.assertIsNone(row["tests"], text)

    def test_ctest_skipped_details_are_not_parsed(self):
        text = (
            "2 - test_b (Skipped)\n"
            "100% tests passed, 0 tests failed out of 3\n"
        )
        row = compact(text, 0)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual((row["tests"], row["skipped"], row["failures"], row["errors"]), (3, 0, 0, 0))

    def test_ctest_retains_summary_shape_and_clean_diagnostics(self):
        line = "67% tests passed, 1 tests failed out of 3"
        text = "\x1b[31m" + line + "\x1b[0m\r\n"
        row = compact(text, 0)
        self.assertEqual(
            set(row),
            {"status", "exit_code", "tests", "skipped", "failures", "errors",
             "diagnostics", "raw_chars", "summary_chars"})
        self.assertEqual(row["raw_chars"], len(text))
        self.assertEqual(row["summary_chars"], len(json.dumps(row, ensure_ascii=False, separators=(",", ":"))))
        self.assertIn(line, row["diagnostics"])

    def test_unknown_log_semantics_remain(self):
        row = compact("ok", 0)
        self.assertEqual((row["status"], row["tests"]), ("EXIT_ZERO", None))
        self.assertEqual(compact("ok", 1)["status"], "FAILED")
        with_ctest = compact("hello\n100% tests passed, 0 tests failed out of 2\n", 0)
        self.assertEqual((with_ctest["status"], with_ctest["tests"]), ("PASS", 2))


if __name__ == "__main__":
    unittest.main()