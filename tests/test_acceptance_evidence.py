import unittest
from scripts.run_acceptance_tests import suite_passed, test_counts as parse


class AcceptanceEvidence(unittest.TestCase):
    def test_unittest_requires_a_positive_complete_result(self):
        for footer in ("", "OK (skipped=3)", "FAILED", "OK (unexpected successes=1)",
                       "OK (unknown=1)", "OK (skipped=1, skipped=1)", "OK\nRan 1 test in 0s\nOK"):
            with self.subTest(footer=footer):
                self.assertFalse(suite_passed(0,parse("Ran 3 tests in 0s\n\n"+footer,"python")))
        self.assertFalse(suite_passed(0,parse("Ran 0 tests in 0s\nOK","python")))
        self.assertFalse(suite_passed(0,parse('{"total":1,"passed":1,"failed":0}',"python")))
        row=parse("Ran 3 tests in 0s\r\n\r\nOK (skipped=1)\r\n","python")
        self.assertTrue(suite_passed(0,row))
        self.assertFalse(suite_passed(1,row))

    def test_adapter_and_json_evidence(self):
        for n in (0,1):
            footer=f"Total 21 | Passed {21-n} | Failed 0 | Errors {n} | Skipped 0"
            self.assertEqual(suite_passed(0,parse(footer,"antigravity")),not n)
        for total,passed,ok in [(2,1,False),(2,2,True),(1,True,False),(0,0,False)]:
            import json
            text=json.dumps(dict(total=total,passed=passed,failed=[]))
            self.assertEqual(suite_passed(0,parse(text,"af05")),ok)
        self.assertFalse(suite_passed(0,parse('{"total":1,"passed":1,"failed":0,"ok":false}',"af05")))

    def test_node_requires_all_counts(self):
        text="# tests 2\n# pass 1\n# fail 0\n# cancelled 0\n# skipped 1\n# todo 0\n"
        self.assertTrue(suite_passed(0,parse(text,"node")))
        for bad in (text*2,text.replace("pass 1","pass 2"),text.replace("cancelled 0","cancelled 1"),
                    text.replace("# todo 0","")):
            self.assertFalse(suite_passed(0,parse(bad,"node")))
