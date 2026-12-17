import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_native as native
from agenthub_orchestration.lean import run
from agenthub_orchestration.lean_transport import TransportError


class Mixed(unittest.TestCase):
    def setUp(self):
        self.folder=Path(self.enterContext(tempfile.TemporaryDirectory()))/"run-test"
        self.folder.mkdir()
        self.job=dict(goal="add feature",harness="native",mode="MIXED",
                      workers=["cn-deepseek","intl-deepseek","doubao-dsflash"],
                      leader_plan=dict(strategy="test",risks="range",acceptance="build"),
                      tasks={"include/a.hpp":"edit","tests/test.cpp":"test"},
                      inputs={"include/a.hpp":"original","secret":"do-not-share"},
                      private_inputs=["secret"],check=[sys.executable,"-c","pass"],
                      worker_acceptance=dict(min_cases=1,check=[sys.executable,"-c",
                      "from pathlib import Path; assert Path('acceptance.cpp').exists(); print('AH_CASE 1 PASS')"]))
        self.routes=[]

    def text(self,channel,model,prompt,timeout):
        self.routes.append(channel)
        self.assertEqual(model,"deepseek-v4.1-flash")
        self.assertNotIn("do-not-share",prompt)
        if "original_headers" in prompt:
            self.assertNotIn("do-it",prompt)
            return '```cpp\ncheck(1==1);\n```'
        if "changes" in prompt:
            self.assertIn("AH_CASE",prompt)
            self.assertIn("updated",prompt)
            return '{"verdict":"PASS","reason":"ok"}'
        return '{"advice":"do-it"}'

    def cli(self,work,model,prompt,timeout):
        self.routes.append("doubao")
        self.assertIn("do-it",prompt)
        self.assertNotIn("AH_CASE",prompt)
        self.assertFalse((work/"acceptance.cpp").exists())
        (work/"include/a.hpp").write_text("updated"+str(len(self.routes)))
        (work/"tests").mkdir(exist_ok=True)
        (work/"tests/test.cpp").write_text("test")
        return "ok",{}

    def execute(self,call,limit=6):
        with patch.object(native,"launch",self.cli):
            return run(self.folder,self.job,limit=limit,call=call)

    def test_team(self):
        row=self.execute(self.text)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual(self.routes,["intl","cn","doubao","intl"])
        from agenthub_orchestration.lean_submit import receipt
        self.assertEqual(receipt(self.folder,row)["wb"],["intl","cn","intl"])
        self.assertEqual(self.execute(self.text),row)
        self.assertEqual(len(self.routes),4)

    def test_review_repair(self):
        def fix(*args):
            result=self.text(*args)
            if len(self.routes)==4:
                return '{"verdict":"FIX","reason":"wrong result for zero"}'
            return result
        row=self.execute(fix)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual(row["repairs"],1)
        self.assertEqual(self.routes[-2:],["doubao","intl"])

    def test_budget_reserves_final_check(self):
        row=self.execute(self.text,3)
        self.assertEqual(row["status"],"BLOCKED")
        self.assertEqual(self.routes,[])

    def test_bad_reference_expectation_never_reaches_implementation(self):
        self.job["reference"]={"include/a.hpp":"private-reference"}
        self.job["worker_acceptance"]["check"][-1] = (
            "from pathlib import Path; a=Path('include/a.hpp').read_text();"
            "print('AH_CASE 1 FAIL' if 'private-reference' in a else 'AH_CASE 1 PASS')")
        def check(*args):
            self.assertNotIn("private-reference",args[2])
            return self.text(*args)
        row=self.execute(check)
        self.assertEqual(row["status"],"BLOCKED")
        self.assertNotIn("doubao",self.routes)
        self.assertFalse((self.folder/"candidate").exists())

    def test_reject_tautology_and_repair(self):
        def check(*args):
            result=self.text(*args)
            if len(self.routes)==2:
                return "check(test() || true);"
            return result
        row=self.execute(check)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual(self.routes,["intl","cn","intl","doubao","intl"])
        self.assertTrue((self.folder/"rejected-design-0.json").exists())

    def test_refusal_stops(self):
        def refused(*args):
            self.routes.append(args[0])
            raise TransportError("refused")
        self.assertEqual(self.execute(refused)["status"],"BLOCKED")
        self.assertEqual(self.routes,["intl"])

    def test_truncation_changes_task_and_keeps_review(self):
        def short(channel,model,prompt,timeout):
            if channel=="cn" and "prefix" in prompt:
                self.routes.append(channel)
                raise TransportError("truncated")
            if "prefix" in prompt:
                self.assertIn("500 tokens",prompt)
            return self.text(channel,model,prompt,timeout)
        row=self.execute(short)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual(self.routes,["intl","cn","intl","doubao","intl"])

    def test_quota_fallback(self):
        def busy(*args):
            if not self.routes:
                self.routes.append(args[0])
                raise TransportError("429")
            return self.text(*args)
        row=self.execute(busy)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual(self.routes,["intl","cn","cn","doubao","cn"])
