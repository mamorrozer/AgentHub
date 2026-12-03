# -*- coding: utf-8 -*-
"""Deterministic file fixtures written by fake virtual workers.

These are synthetic files for the offline example.  A real worker would write
whatever it wants; Local then executes the resulting code for real.
"""
from __future__ import annotations

CALC_V1 = '''"""Tiny calculator module (collaboration fixture)."""


def add(a, b):
    return a + b


def sub(a, b):
    return a - b


def mul(a, b):
    return a * b


def safe_div(a, b):
    if b == 0:
        raise ValueError("division by zero")
    return a / b
# REVIEW-BLOCKER: zero-division policy was not reviewed
'''

CALC_V2 = '''"""Tiny calculator module (collaboration fixture, reviewed)."""


def add(a, b):
    return a + b


def sub(a, b):
    return a - b


def mul(a, b):
    return a * b


def safe_div(a, b):
    if b == 0:
        raise ValueError("division by zero")
    return a / b
'''

CALC_BUGGY = '''"""Tiny calculator module (buggy fixture for Local regression)."""


def add(a, b):
    return a + b


def sub(a, b):
    return a - b


def mul(a, b):
    return a * b


def safe_div(a, b):
    return a / b
'''

CALC_TESTS = '''import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from calc import add, sub, mul, safe_div


class CalcTest(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(2, 3), 5)

    def test_sub(self):
        self.assertEqual(sub(5, 3), 2)

    def test_mul(self):
        self.assertEqual(mul(4, 3), 12)

    def test_safe_div_ok(self):
        self.assertEqual(safe_div(6, 3), 2)

    def test_safe_div_zero(self):
        with self.assertRaises(ValueError):
            safe_div(1, 0)


if __name__ == "__main__":
    unittest.main()
'''

TEMPLATES = {
    "calc_v1": CALC_V1,
    "calc_v2": CALC_V2,
    "calc_buggy": CALC_BUGGY,
    "calc_fixed": CALC_V2,
    "calc_tests": CALC_TESTS,
}


def render(template: str) -> str:
    if template not in TEMPLATES:
        raise KeyError("unknown fixture template: %s" % template)
    return TEMPLATES[template]
