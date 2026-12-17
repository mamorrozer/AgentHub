import unittest

from agenthub_orchestration.lean_check import compact


class CTestProgressTests(unittest.TestCase):
    def assert_counts(self, text, tests, skipped, status="PASS"):
        row = compact(text, 0)
        self.assertEqual((row["tests"], row["skipped"], row["status"]),
                         (tests, skipped, status))

    def test_replayed_progress_does_not_turn_a_pass_into_all_skipped(self):
        line = "1/2 Test #91: skip ...***Skipped 0.00 sec\n"
        self.assert_counts(
            line * 2 + "01/02 Test #091: skip ...***Skipped\n"
            "100% tests passed, 0 tests failed out of 2\n", 2, 1)

    def test_either_shared_position_or_shared_test_number_is_a_duplicate(self):
        self.assert_counts(
            "4/4 Test #201: last ...***Skipped\n"
            "04/4 Test #203: replay ...***Skipped\n"
            "2/4 Test #0201: replay ...***Skipped\n"
            "1/4 Test #220: first ...***Skipped\n"
            "100% tests passed, 0 tests failed out of 4\n", 4, 2)

    def test_invalid_progress_cannot_displace_valid_rows(self):
        self.assert_counts(
            "0/3 Test #20: zero ...***Skipped\n"
            "4/3 Test #21: beyond ...***Skipped\n"
            "1/3 Test #000: invalid ...***Skipped\n"
            "1/0 Test #20: invalid ...***Skipped\n"
            "1/3 Test #20: valid ...***Skipped\n"
            "100% tests passed, 0 tests failed out of 3\n", 3, 1)

    def test_only_matching_totals_in_the_current_segment_count(self):
        self.assert_counts(
            "1/3 Test #45: incomplete ...***Skipped\n"
            "1/2 Test #45: selected ...***Skipped\n"
            "100% tests passed, 0 tests failed out of 2\n"
            "100% tests passed, 0 tests failed out of 3\n"
            "1/2 Test #45: orphan ...***Skipped\n"
            "No tests were found!!!\n"
            "100% tests passed, 0 tests failed out of 2\n"
            "1/2 Test #45: repeated run ...***Skipped\n"
            "100% tests passed, 0 tests failed out of 2\n", 9, 2)

    def test_interleaved_summaries_keep_their_own_counts(self):
        self.assert_counts(
            "  02/02 Test #503:\tcase B ...\x1b[33m***Skipped\x1b[0m 1 sec\r\n"
            "=== 2 passed, 1 skipped in 0.04s ===\n"
            "Ran 1 test in 0.02s\n"
            "2/2 Test #503: case B ...***Skipped 1 sec\n"
            "OK\n"
            "1/2 Test #395: case A ...***Skipped\t\n"
            "100% tests passed, 0 tests failed out of 2\n", 6, 3)

    def test_progress_does_not_consume_the_pending_unittest_result(self):
        self.assert_counts(
            "Ran 1 test in 0.02s\n"
            "9/10 Test #3: completed ...   Passed 0.01 sec\n"
            "OK\n"
            "10/10 Test #30: omitted ...***Skipped\n"
            "100% tests passed, 0 tests failed out of 10\n", 11, 1)

    def test_long_padding_and_near_misses(self):
        for pad in ("." * 100_000, " " * 100_000):
            with self.subTest(padding=pad[0]):
                self.assert_counts(
                    f"1/3 Test #8: {pad}case{pad}***Skipped 0.01 sec\n"
                    "Ran 1 test in 0.02s\n"
                    f"2/3 Test #9: {pad}***Skipped 0.01 sec extra\n"
                    f"3/3 Test #10: other{pad}Passed 0.01 sec\n"
                    "OK\n"
                    "100% tests passed, 0 tests failed out of 3\n", 4, 1)
