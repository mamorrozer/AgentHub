import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_native, lean_submit, lean_apply
from agenthub_orchestration.lean import run


class Scoped(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root/"run-edit"
        for part in ("src","tests","run-edit"):
            (self.root/part).mkdir()
        self.path=self.root/"src/a.py"
        self.text="# PRIVATE\n"*3000+"def helper(x): return abs(x)\ndef f(x): return x\n"
        self.path.write_bytes(self.text.encode())
        self.old="import unittest, a\nclass T(unittest.TestCase):\n    def test_value(self): self.assertEqual(a.f(2),2)\n"
        (self.root/"tests/test_old.py").write_text(self.old)
        self.spec=dict(goal="absolute value",sources=["src/a.py"],regression="tests/test_old.py",
                       test="tests/test_new.py",symbol="f",lookup=["helper"])
        self.calls=[]

    def execute(self,query="helper",extra=""):
        job=lean_submit.prepare(self.spec,"preserve interface",self.root)
        job.update(fix_test=self.spec["test"],fix_location=True)
        def worker(work,model,prompt,timeout):
            self.calls.append(prompt)
            self.assertNotIn("PRIVATE",str(prompt)+(work/"src/a.py").read_text())
            if len(self.calls)==1 and query:
                self.assertNotIn("return abs",prompt)
                (work/"AH_CONTEXT.json").write_text(json.dumps({"function":query}))
            else:
                if query:
                    self.assertIn("return abs",prompt)
                (work/"src/a.py").write_text("def f(x): return helper(x)\n"+extra)
                (work/self.spec["test"]).write_text(self.old.replace("f(2)","f(-2)"))
            return "done",{}
        with patch.object(lean_native,"launch",worker):
            return run(self.folder,job,limit=2)

    def test_request_merge_retest_and_drift(self):
        result=self.execute()
        self.assertEqual(result["status"],"CHECK_EXIT_ZERO",result)
        report=lean_submit.receipt(self.folder,result)
        self.assertEqual(report["matched_failures"],1)
        self.assertEqual(len(self.calls),2)
        self.assertNotIn("PRIVATE",str(report))
        (self.folder/"delivery.json").write_text(json.dumps(report))
        self.path.write_text("changed")
        with self.assertRaisesRegex(ValueError,"differs"):
            lean_apply.handoff(self.folder,self.root)

    def test_scope_escape(self):
        self.assertEqual(self.execute(None,"outside = 1\n")["status"],"BLOCKED")
        self.assertEqual(len(self.calls),1)

    def test_forbidden_request(self):
        self.assertEqual(self.execute("../private")["status"],"BLOCKED")
        self.assertEqual(len(self.calls),1)

    def test_duplicate_symbol(self):
        self.path.write_bytes((self.text+"def f(x): return x").encode())
        with self.assertRaises(ValueError):
            lean_submit.prepare(self.spec,"p",self.root)

    def test_restore_boundary_without_absorbing_next_line(self):
        from agenthub_orchestration.lean_scope import merge
        for end in ("\n","\r\n"):
            source="def f(): return 1"+end+"x = 0"+end
            job={"scope":{"path":"m","symbol":"f"},"inputs":{"m":source}}
            output={"m":"def f(): return 2"}
            merge(job,output)
            self.assertEqual(output["m"],source.replace("return 1","return 2"))
            with self.assertRaises(ValueError):
                merge(job,{"m":"def f(): return 2\nx = 3"})

    def test_scoped_diagnostics_only_return_owned_names(self):
        from agenthub_orchestration.lean_scope import feedback
        info=dict(status="FAILED",diagnostics=["FAIL: test_wrap (a.T.test_wrap)",
                  "FAIL: test_private (secret)", "hidden detail"])
        self.assertEqual(feedback(info,"def test_wrap(): pass"),
                         dict(status="FAILED",failed_tests=["test_wrap"]))
