"""Offline mutation search and independent interpreter checks."""
import unittest

from engine import semantic_repair as repair


def suite(name, rows):
    return ("from pkg.foo import " + name + "\n\ndef test_behavior():\n" +
            "".join(f"    assert {name}({arg!r}) == {expected!r}\n" for arg, expected in rows)).encode()


class RepairTests(unittest.TestCase):
    def check(self, source, cases, wanted, strategy=1):
        source, wanted = source.encode(), wanted.encode()
        before = repair.outcomes(source, cases, "pkg.foo")
        self.assertTrue(any(not r["passed"] for r in before))
        self.assertEqual(before, repair.outcomes(source, cases, "pkg.foo", review=True))
        if strategy == 2:
            self.assertIsNone(repair.propose(source, cases, "pkg.foo", 1))
            self.assertFalse(repair.allowed(source, wanted, 1))
        result = repair.propose(source, cases, "pkg.foo", strategy)
        self.assertEqual(result, wanted)
        self.assertTrue(repair.allowed(source, wanted, strategy))
        self.assertFalse(repair.allowed(source, wanted + b"# other edit", strategy))
        after = repair.outcomes(result, cases, "pkg.foo", review=True)
        self.assertTrue(all(r["passed"] for r in after))
        self.assertEqual(after, repair.outcomes(result, cases, "pkg.foo"))

    def test_boundaries(self):
        self.check("# café\r\ndef eligible(n: int) -> bool: return n > 18\r\n",
                   suite("eligible", [(17, False), (18, True), (19, True)]),
                   "# café\r\ndef eligible(n: int) -> bool: return n >= 18\r\n")

    def test_second_pass(self):
        self.check("def inside(n): return n > 1 and n < 4",
                   suite("inside", [(n, 1 <= n <= 4) for n in range(6)]),
                   "def inside(n): return n >= 1 and n <= 4", 2)

    def test_logic(self):
        self.check("def edge(n): return n < 1 and n > 4",
                   suite("edge", [(n, n < 1 or n > 4) for n in range(6)]),
                   "def edge(n): return n < 1 or n > 4")

    def test_strings_and_slice(self):
        self.check("def label(s): return s.strip().lower()",
                   suite("label", [(" Ab ", "AB"), ("ß", "SS")]),
                   "def label(s): return s.strip().upper()")
        self.check("def head(items): return items[:2]",
                   suite("head", [([1,2,3,4], [1,2,3]), ([], [])]),
                   "def head(items): return items[:3]")

    def test_ambiguity_and_noop(self):
        source = b"def f(n): return n > 2"
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            repair.propose(source, suite("f", [(2, True), (1, False)]), "pkg.foo", 1)
        self.assertIsNone(repair.propose(source, suite("f", [(1, False), (3, True)]), "pkg.foo", 1))

    def test_reject_unsafe_and_unreviewed_syntax(self):
        good = b"def f(n): return n > 1"
        cases = suite("f", [(1, True), (2, True)])
        for source in (b"def f(n): return n or __import__('os')", b"def f(n): return n.__class__",
                       b"def f(n): return n[0]", b"def f(n): return n * 999999",
                       b"@external\ndef f(n): return n > 1", b"def f(n: external()): return n > 1"):
            with self.assertRaises(ValueError):
                repair.outcomes(source, cases, "pkg.foo")
        for tests in (cases.replace(b"pkg.foo", b"other"), cases + b"assert False",
                      cases + b"print(1)", cases.replace(b"f(2)", b"f(1)")):
            with self.assertRaises(ValueError):
                repair.outcomes(good, tests, "pkg.foo")
        self.assertFalse(repair.allowed(good, b"def f(n): return True", 1))

