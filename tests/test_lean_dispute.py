import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_native as native, lean_dispute as dispute
from agenthub_orchestration.lean import run
from agenthub_orchestration.lean_submit import receipt


class Dispute(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))/"run-test"
        self.folder.mkdir()
        self.roles = []
        self.source = 'check(foo(3) == bad);\ncheck(foo(4) == good);\n'
        # Simulate the harness, not the workers. A corrected RHS fixes only #1.
        checker = r"""
from pathlib import Path
import re
s = Path("acceptance.cpp").read_text()
probe = "AH_DIFF" in s
code = Path("include/a.hpp").read_text()
for i,fail in enumerate(["bad" in s, code=="broken"],1):
    if fail and probe:
        key = re.findall(r"AH_DIFF (\d+)",s)[i-1]
        print("AH_DIFF",key,'{"z":3,"a":0}\t{"z":9}' if i==1 else '{"z":0}\t{"z":4}')
    print("AH_CASE",i,"FAIL" if fail else "PASS")
exit(int("bad" in s or code=="broken"))
"""
        self.job = dict(goal="derive expected mapping",harness="native",mode="RESOLVE",
            native_timeout=20,workers=["cn-deepseek","intl-deepseek","doubao-dsflash"],
            leader_plan=dict(strategy="range",risks="old",acceptance="check"),
            tasks={"include/a.hpp":"fix","tests/test.cpp":"test"},
            inputs={"include/a.hpp":"broken","tests/old.cpp":"frozen"},
            baseline_test="tests/old.cpp",dispute_test="tests/test.cpp",
            dispute_source=self.source,check=[sys.executable,"-c","pass"],
            worker_acceptance=dict(min_cases=2,check=[sys.executable,"-c",checker]))
        self.conflict = self.unresolved = False

    def text(self,channel,model,prompt,timeout):
        obj = json.loads(prompt)
        self.roles.append(channel)
        if "method" in obj:
            self.assertNotIn("bad",prompt)
            self.assertNotIn("broken",prompt)
            self.assertNotIn("good",prompt)
            tie = "quote" in obj["method"]
            if tie:
                self.assertEqual(list(obj["inputs"].values()),["foo(3)"])
            votes = {key:({"z":3,"a":0} if call=="foo(3)" else {"z":4})
                     for key,call in obj["inputs"].items()}
            if (channel=="cn" and self.conflict) or (tie and self.unresolved):
                votes[next(iter(votes))] = {"z":7 if tie else 9}
            return json.dumps(dict(values=votes,reason="ok",quote="expected mapping"))
        if "changes" in obj:
            return '{"verdict":"PASS","reason":"ok"}'
        if "original_headers" in obj:
            return self.source
        return '{"advice":"ok"}'

    def native(self,work,model,prompt,timeout):
        self.roles.append("doubao")
        self.assertFalse((work/"acceptance.cpp").exists())
        if self.job["mode"]=="MIXED" and self.roles.count("doubao")==1:
            (work/"tests/test.cpp").write_text("local check")
        else:
            self.assertIn("foo(4)",prompt)
            self.assertNotIn("foo(3)",prompt)
            (work/"include/a.hpp").write_text("fixed")
        return "ok",{}

    def execute(self,limit=4):
        with patch.object(native,"launch",self.native):
            return run(self.folder,self.job,limit=limit,call=self.text)

    def test_code_and_test(self):
        result = self.execute()
        self.assertEqual(result["status"],"CHECK_EXIT_ZERO",result)
        self.assertEqual(receipt(self.folder,result)["fixes"],["TEST","CODE"])
        self.assertEqual(self.execute(),result)
        self.assertEqual(len(self.roles),4)
        self.assertEqual(json.loads((self.folder/"dispute.json").read_text())["remaining"],["2"])

    def test_test_only(self):
        self.job["inputs"]["include/a.hpp"]="correct"
        row=self.execute()
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertNotIn("doubao",self.roles)

    def test_disagreement_cached(self):
        self.conflict=True
        for _ in range(2):
            row=self.execute()
            self.assertEqual(row["status"],"BLOCKED",row)
            self.assertIn("disagree",row["reason"])
        self.assertEqual(len(self.roles),2)
        self.assertFalse((self.folder/"candidate").exists())

    def test_recheck(self):
        self.job["reconcile"]=self.conflict=True
        row=self.execute(5)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual(len(self.roles),5)

    def test_recheck_cannot_invent_answer(self):
        self.job["reconcile"]=self.conflict=self.unresolved=True
        row=self.execute(5)
        self.assertIn("not consistent",row["reason"])
        self.assertNotIn("doubao",self.roles)

    def test_no_budget_to_repair(self):
        row=self.execute(3)
        self.assertIn("budget",row["reason"])
        self.assertNotIn("doubao",self.roles)

    def test_mixed_routes_dispute_before_implementation_retry(self):
        self.job["mode"]="MIXED"
        row=self.execute(7)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual(self.roles.count("doubao"),2)
        self.assertEqual(receipt(self.folder,row)["matrix"],2)
        self.assertTrue((self.folder/"matrix-revised.json").exists())

    def test_unchanged_old_regression_required(self):
        self.job["check"]=[sys.executable,"-c","exit(1)"]
        row=self.execute()
        self.assertIn("old regression failed",row["reason"])
        self.assertFalse((self.folder/"candidate").exists())

    def test_mixed_test_only_skips_second_implementation(self):
        self.job.update(mode="MIXED",reconcile=True)
        self.job["inputs"]["include/a.hpp"]="correct"
        row=self.execute(6)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual(self.roles.count("doubao"),1)
        self.assertEqual(row["repairs"],0)

    def test_bad_case_pair(self):
        report={"total":1}
        with patch.object(dispute,"run_matrix",return_value=(report,["1"],"AH_DIFF 1 a\tb\nAH_CASE 2 FAIL")):
            with self.assertRaisesRegex(RuntimeError,"unmatched"):
                dispute.evidence(None,None,None,self.source,report,["1"])

    def test_mixed_majority_per_case(self):
        # Recheck agrees with CN for one case and INTL for the other.
        self.job["reconcile"]=True
        original=self.text
        def opposite(channel,model,prompt,timeout):
            obj=json.loads(prompt)
            if "method" not in obj:
                return original(channel,model,prompt,timeout)
            self.roles.append(channel)
            tie="quote" in obj["method"]
            values={"1":{"z":3,"a":0},"2":{"z":4}}
            if not tie:
                values["2" if channel=="cn" else "1"]={"z":7}
            return json.dumps(dict(values=values,reason="ok",quote="expected mapping"))
        self.text=opposite
        row=self.execute(5)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual(row["fixes"],["TEST","CODE"])
        self.assertEqual(len(self.roles),5)

    def test_keep_resolved_evidence_but_block_partial_patch(self):
        with self.assertRaisesRegex(RuntimeError,"UNRESOLVED lines 2"):
            dispute.correct(self.source,{"1":("a","b"),"2":("a","b")},{},{"1":"a"},
                            folder=self.folder,ids=["A","B"])
        decisions=json.loads((self.folder/"decisions.json").read_text())
        self.assertEqual(decisions["A"]["kind"],"TEST")
        self.assertEqual(decisions["B"]["kind"],"UNRESOLVED")
        self.assertFalse((self.folder/"candidate").exists())

    def test_json_semantics_are_diagnostic_only(self):
        actual='{"x":1,"a":true}'
        rows={"a":(actual,'{"a":true,"x":1}'),"b":(actual,'{ "x": 1,"a":true}'),
              "c":(actual,'{"x":1,"a":1}'),"d":(actual,actual)}
        decisions=dispute.classify(rows,{k:actual for k in rows})
        self.assertEqual([v["kind"] for v in decisions.values()],
                         ["UNRESOLVED","UNRESOLVED","TEST","UNRESOLVED"])
        self.assertIn("structure equal",decisions["a"]["reason"])
        self.assertIsNone(dispute.structure('{"x":1,"x":1}'))

    def test_parser_and_unknown_values(self):
        with self.assertRaises(ValueError):
            dispute.parse_vote('{"values":{"a":{},"a":{}}}')
        with self.assertRaisesRegex(RuntimeError,"neither"):
            dispute.correct(self.source,{"1":("a","b")},{},{"1":"c"})
        self.assertEqual(dispute.instrument("check(f(a) || g(b) == hidden);")[1],{})
        with self.assertRaises(RuntimeError):
            dispute.strengthen("check(true);")
