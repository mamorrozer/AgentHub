"""A12 process success requires every distinct contract to have run and passed."""
import unittest

from tests.a12.runner import REQUIRED_CASES, all_passed


class AcceptanceGateTests(unittest.TestCase):
    def test_exact_coverage(self):
        cases = [dict(case_id=name, outcome="PASS") for name in sorted(REQUIRED_CASES)]
        counts = dict(tests=19, failures=0, errors=0, skipped=0, expected_failures=0,
                      unexpected_successes=0)
        self.assertTrue(all_passed(dict(cases=cases, unittest=counts)))
        for outcome in ("PENDING", "NOT_VERIFIED", "BLOCKED", "FAIL"):
            incomplete = [*cases[:-1], dict(cases[-1], outcome=outcome)]
            self.assertFalse(all_passed(dict(cases=incomplete, unittest=counts)))
        for incomplete in ([], cases[:-1], [*cases[:-1], cases[0]]):
            self.assertFalse(all_passed(dict(cases=incomplete, unittest=counts)))
        self.assertFalse(all_passed(dict(cases=cases, unittest=dict(counts, skipped=1))))
