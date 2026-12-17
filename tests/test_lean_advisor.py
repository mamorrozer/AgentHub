import json
import sys
import unittest
from unittest.mock import patch
from tests import test_lean_c11 as c
from agenthub_orchestration import lean_native, lean_submit
from agenthub_orchestration.lean import run


class Advice(unittest.TestCase):
    def setUp(self):
        self.fixture=c.C11Submit()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.job=self.fixture.job
        self.job["check"]=[sys.executable,"-c","print('AH_NEW_SUITE');[print('AH_CASE',i,'PASS') for i in range(12)]"]
        self.calls=[]

    def launch(self,cap,fix=False):
        def edit(work,model,prompt,timeout):
            if self.job.get("advisor"):
                self.assertIn("preserve order",prompt)
            if self.calls:
                self.assertIn("negative case",prompt)
            self.fixture.write(work,model,prompt,timeout)
            if self.calls:
                (work/c.SOURCE).write_text(c.IMPL+"\n")
            self.calls.append("edit")
            return "ok",{}
        def answer(channel,model,prompt,timeout):
            self.assertNotIn("private.c",prompt)
            if "invariants" in prompt:
                self.fixture.calls.append("plan")
                return '{"invariants":"preserve order","risk":"rounding"}'
            self.calls.append("review")
            if fix and len(self.calls)==2:
                return '{"verdict":"FIX","reason":"negative case","input":"-2","expected":"2","actual":"-2"}'
            return '{"verdict":"PASS","reason":"checked"}'
        with patch.object(lean_native,"launch",edit):
            return run(self.fixture.folder,self.job,limit=cap,call=answer)

    def test_advice_keeps_reviewer(self):
        self.job["advisor"]="cn-deepseek"
        result=self.launch(3)
        self.assertEqual(result["status"],"CHECK_EXIT_ZERO",result)
        self.assertEqual(self.calls,["edit","review"])
        self.assertEqual(self.fixture.calls.count("plan"),1)
        self.assertEqual(lean_submit.receipt(self.fixture.folder,result)["advisor"],"cn-deepseek")

    def test_reserve_before_spending(self):
        self.job["advisor"]="cn-deepseek"
        self.assertEqual(self.launch(2)["status"],"BLOCKED")
        self.assertFalse(self.calls)

    def test_review_repair_and_recheck(self):
        result=self.launch(4,True)
        self.assertEqual(result["status"],"CHECK_EXIT_ZERO",result)
        self.assertEqual(self.calls,["edit","review","edit","review"])
        review=self.fixture.folder/"review-1.json"
        review.write_text("{}")
        with self.assertRaises(ValueError):
            lean_submit.receipt(self.fixture.folder,result)
