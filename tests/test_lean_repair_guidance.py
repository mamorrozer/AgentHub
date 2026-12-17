import unittest

from agenthub_orchestration.lean_native import _python_fix_feedback


class PythonFixFeedback(unittest.TestCase):
    fix = "tests/test_new.py"
    source = """class T(unittest.TestCase):
    def test_other(self): self.assertTrue(UNRELATED)
    def test_pair(self):
        a = 0  # COMMENT
        b = 7
        self.assertEqual(pair(a, b), (0, 7))
"""

    def setUp(self):
        self.info = dict(status="FAILED", targets=[self.fix],
                         diagnostics=["FAIL: test_pair (test_new.T.test_pair)", "SECRET traceback"])

    def test_uses_only_new_method(self):
        result = _python_fix_feedback(self.info, self.fix, self.source)
        self.assertIn("a = 0", str(result))
        self.assertIn("self.assertEqual(pair(a, b), (0, 7))", str(result))
        self.assertIn("按契约", str(result))
        self.assertNotRegex(str(result), "SECRET|UNRELATED|COMMENT")
        self.assertIn("SECRET traceback", self.info["diagnostics"])

    def test_cannot_match_project_test_by_name(self):
        for mismatch in (dict(targets=["tests/test_public.py"]),
                         dict(diagnostics=["FAIL: test_pair (test_public.T.test_pair)"]),
                         dict(status="REGRESSION_NOT_PROVEN")):
            info = {**self.info, **mismatch}
            self.assertIs(_python_fix_feedback(info, self.fix, self.source), info)

    def test_bounded_and_parse_failure_safe(self):
        self.assertIs(_python_fix_feedback(self.info, self.fix, "class"), self.info)
        source = self.source.replace("a = 0", "a = '" + "x"*10000 + "'")
        result = _python_fix_feedback(self.info, self.fix, source)
        self.assertLess(len(str(result)), 600)

    def test_indexed_subtest_uses_only_local_item(self):
        source = """class T(unittest.TestCase):
    def test_pair(self):
        cases = [UNRELATED, ({"total": 5}, ok)]
        for i, pair in enumerate(cases):
            with self.subTest(i=i): self.check(pair)
"""
        info = dict(self.info,diagnostics=[self.info["diagnostics"][0]+" (i=1)", "SECRET"])
        result = _python_fix_feedback(info,self.fix,source)
        self.assertIn("total",str(result))
        self.assertNotRegex(str(result),"SECRET|UNRELATED")
        for changed in (source.replace("enumerate(cases)", "enumerate(cases, 1)"),
                        source.replace("UNRELATED, ", "")):
            self.assertIs(_python_fix_feedback(info,self.fix,changed),info)
