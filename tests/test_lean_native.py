import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration.lean import run
from agenthub_orchestration import lean_native as native


class NativeTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))/"run-native"
        self.folder.mkdir()
        self.job = dict(goal="unit", harness="doubao", max_repairs=1,
                        leader_plan=dict(strategy="api", risks="bad", acceptance="check"),
                        tasks={"mod":"implement","unit":"tests"},
                        inputs={"mod":"original", "private":"not shared", "context":"original"},
                        private_inputs=["private"],
                        check=[sys.executable, "-c",
                               "from pathlib import Path as P;assert P('private').exists();"
                               "assert P('context').read_text()=='original';"
                               "assert P('mod').read_text()=='good'"])
        self.calls = []

    def fake(self, work, model, prompt, timeout):
        self.calls.append(model)
        self.assertFalse((work/"private").exists())
        self.assertNotIn("not shared", prompt)
        self.assertEqual((work/"context").read_text(), "original")
        if model == native.FLASH:
            (work/"mod").write_text("good" if len(self.calls)>1 else "bad")
            (work/"unit").write_text("tests")
            (work/"context").write_text("modified")
            (work/"unwanted").write_text("ignore")
            return "done", {"Write":3}
        (work/"mod").write_text("review tampering")
        return "PASS", {"Read":1}

    def test_hidden_repair_and_isolated_review(self):
        with patch.object(native, "launch", self.fake):
            row = run(self.folder,self.job,limit=3)
            self.assertEqual(row["status"], "CHECK_EXIT_ZERO", row)
            self.assertEqual(run(self.folder), row)
        self.assertEqual(self.calls,[native.FLASH,native.FLASH,native.SEED])
        self.assertEqual((self.folder/"candidate/mod").read_text(),"good")
        self.assertFalse((self.folder/"candidate/unwanted").exists())
        self.assertFalse((self.folder/"candidate/private").exists())
        self.assertTrue((self.folder/"module-evidence.json").is_file())

    def test_independent_review_fix(self):
        self.calls.append("start")
        def review(*args):
            answer = self.fake(*args)
            if len(self.calls)==3:
                return "FIX unit: more tests", {}
            if len(self.calls)==4:
                (args[0]/"unit").write_text("additional tests")
            return answer
        with patch.object(native, "launch", review):
            row=run(self.folder,self.job,limit=4)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual(row["repairs"],1)

    def test_budget(self):
        with patch.object(native, "launch", self.fake):
            row=run(self.folder,self.job,limit=2)
        self.assertEqual(row["status"],"BLOCKED")
        self.assertEqual(len(self.calls),1)

    def test_stream(self):
        lines=[b'noise',b'{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Read"}]}}',
               b'{"type":"result","subtype":"success","result":{"content":"PASS"}}']
        self.assertEqual(native.summarize(lines,0),("PASS",{"Read":1}))
        for data, code in [(lines[:-1],0),(lines,1)]:
            with self.assertRaises(RuntimeError):
                native.summarize(data,code)

    def test_explicit_limits(self):
        with patch.object(native,"launch",self.fake):
            row=run(self.folder,dict(self.job,workers=["cn-flash"]),limit=4)
        self.assertEqual(row["status"],"BLOCKED")
        self.assertFalse(self.calls)

    def test_no_rebilling_after_unusable_answer(self):
        with patch.object(native,"launch",return_value=("no edits",{})) as launched:
            self.assertEqual(run(self.folder,self.job,limit=4)["status"],"BLOCKED")
            self.assertEqual(run(self.folder)["status"],"BLOCKED")
        self.assertEqual(launched.call_count,1)

    def test_review_must_be_available_up_front(self):
        with patch.object(native,"launch",self.fake):
            row=run(self.folder,dict(self.job,workers=["doubao-dsflash"]),limit=4)
        self.assertEqual(row["status"],"BLOCKED")
        self.assertFalse(self.calls)

    def test_native_meter_and_resume(self):
        from agenthub_orchestration.lean_meter import main
        from contextlib import redirect_stdout
        from io import StringIO
        with patch.object(native,"launch",self.fake):
            row = run(self.folder,self.job,limit=4)
            self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
            (self.folder/"summary.json").unlink()
            self.assertEqual(run(self.folder)["status"],"CHECK_EXIT_ZERO")
        self.assertEqual(len(self.calls),3)
        with redirect_stdout(StringIO()):
            main([str(self.folder)])
        meter=json.loads((self.folder/"meter.json").read_text())
        self.assertIsNone(meter["worker_tokens"])
        self.assertEqual(meter["native"]["cli_launches"],3)
        self.assertEqual(meter["native"]["tool_calls"],7)
