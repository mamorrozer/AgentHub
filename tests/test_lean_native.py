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
        if "独立审查当前" not in prompt:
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
        self.assertEqual(self.calls,[native.FLASH,native.FLASH,native.FLASH])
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
            row=run(self.folder,dict(self.job,workers=["doubao-seed"]),limit=4)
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

    def test_assertion_on_baseline_only(self):
        self.calls.append("start")
        self.job.update(regression=dict(tests=["unit"],assertion_exit=41),
                        check=[sys.executable,"-c","import pathlib,sys;sys.exit(41 if pathlib.Path('mod').read_text()=='original' else 0)"])
        with patch.object(native,"launch",self.fake):
            row = run(self.folder,self.job,limit=2)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual(self.calls[1:],[native.FLASH,native.FLASH])
        proof=json.loads((self.folder/"module-evidence.json").read_text())
        self.assertEqual(proof["differential"]["baseline_exit"],41)
        self.assertEqual(proof["differential"]["candidate_exit"],0)

    def test_compile_failure_is_not_regression(self):
        self.calls.append("start")
        self.job.update(regression=dict(tests=["unit"],assertion_exit=41), max_repairs=0,
                        check=[sys.executable,"-c","import pathlib,sys;sys.exit(40 if pathlib.Path('mod').read_text()=='original' else 0)"])
        with patch.object(native,"launch",self.fake):
            row=run(self.folder,self.job,limit=2)
        self.assertEqual(row["status"],"FAILED",row)
        self.assertIn("REGRESSION_NOT_PROVEN",row["reason"])
        self.assertFalse((self.folder/"module-evidence.json").exists())

    def test_timeout_retains_partial_and_charge_without_retry(self):
        def timeout(work, model, prompt, seconds):
            (work/"unit").write_text("partial")
            (work/"other").write_text("ignored")
            raise native.NativeTimeout("test timeout")
        with patch.object(native,"launch",side_effect=timeout) as worker, patch.dict(
                "agenthub_orchestration.lean_schedule.DELAYS",{"timeout":0}):
            for row in (run(self.folder,self.job,limit=3),run(self.folder)):
                self.assertEqual((row["status"],row["attempts"],row["remaining"]),("BLOCKED",1,2))
            worker.assert_called_once()
        self.assertEqual(json.loads((self.folder/"partial-0.json").read_bytes()),{"mod":"original","unit":"partial"})

    def test_active_native_still_visible_to_admission_at_899_seconds(self):
        from agenthub_orchestration.lean_schedule import Schedule
        self.job["native_timeout"]=900
        def probe(work,model,prompt,timeout):
            with patch("time.time",return_value=1899):
                schedule=Schedule(self.folder.parent/"cooldown.sqlite")
                self.assertIsNone(schedule.claim("doubao","another","simple"))
            return self.fake(work,model,prompt,timeout)
        with patch("time.time",return_value=1000), patch.object(native,"launch",probe):
            self.assertEqual(run(self.folder,self.job,limit=3)["status"],"CHECK_EXIT_ZERO")

    def test_weak_regression_is_sent_back_without_leader(self):
        self.calls.append("start")
        self.job.update(regression=dict(tests=["unit"],assertion_exit=41),
                        check=[sys.executable,"-c","import pathlib,sys;p=pathlib.Path;sys.exit(41 if p('mod').read_text()=='original' and p('unit').read_text()=='strong' else 0)"])
        def strengthen(work,model,prompt,timeout):
            result=self.fake(work,model,prompt,timeout)
            if "REGRESSION_NOT_PROVEN" in prompt:
                (work/"unit").write_text("strong")
            return result
        with patch.object(native,"launch",strengthen):
            row=run(self.folder,self.job,limit=3)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual(row["repairs"],1)
        self.assertEqual(row["attempts"],3)

    def inspection_job(self):
        self.job["inputs"]["unit"]="old"
        self.job.update(harness="native",inspect=True,regression=dict(tests=["unit"],assertion_exit=41),
                        check=[sys.executable,"-c","import pathlib,sys;p=pathlib.Path;sys.exit(41 if p('mod').read_text()=='original' and p('unit').read_text().endswith('strong') else 0)"])
        return self.job

    def inspect_fake(self,work,model,prompt,timeout):
        self.assertFalse((work/"private").exists())
        if "你负责独立质量巡检" in prompt:
            self.assertEqual((work/"mod").read_text(),"original")
            (work/"unit").write_text("old\nstrong")
            (work/"mod").write_text("not accepted")
            return "scout evidence",{"Edit":2}
        if "独立审查当前" in prompt:
            self.assertNotIn("scout evidence",prompt)
            self.assertEqual((work/"unit").read_text(),"old\nstrong")
            self.assertEqual((work/"mod").read_text(),"good")
            return "PASS",{"Read":1}
        self.assertIn("scout evidence",prompt)
        self.assertEqual((work/"mod").read_text(),"original")
        (work/"unit").write_text("weakened")
        (work/"mod").write_text("good")
        return "done",{"Edit":1}

    def test_discover_then_fix_frozen_test_then_fresh_review(self):
        with patch.object(native,"launch",self.inspect_fake):
            row=run(self.folder,self.inspection_job(),limit=3)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual((self.folder/"candidate/unit").read_text(),"old\nstrong")
        review = (self.folder/"review.patch").read_text()
        self.assertIn("+strong", review)
        self.assertNotIn("not shared", review)
        self.assertEqual(row["attempts"],3)
        self.assertEqual(json.loads((self.folder/"inspection.json").read_text())["exit_code"],41)

    def test_no_finding_has_no_edit(self):
        with patch.object(native,"launch",return_value=("NO_FINDING",{})):
            row=run(self.folder,self.inspection_job(),limit=3)
        self.assertEqual(row["status"],"NO_FINDING")
        self.assertEqual(row["attempts"],1)
        self.assertFalse((self.folder/"candidate").exists())

    def test_unproven_claim_never_reaches_repair(self):
        with patch.object(native,"launch",return_value=("unsupported claim",{})):
            row=run(self.folder,self.inspection_job(),limit=4)
        self.assertEqual(row["status"],"BLOCKED")
        self.assertEqual(row["attempts"],2)
        self.assertFalse((self.folder/"candidate").exists())

    def test_wb_exit_zero_with_error_is_failure(self):
        events=[b'{"type":"system","subtype":"init","model":"ds"}',
                b'{"type":"result","subtype":"error_during_execution","is_error":true,"errors":["Authentication required: login"]}']
        with self.assertRaises(native.NativeAuth):
            native.summarize(events,0,"ds")
        events[-1]=b'{"type":"result","subtype":"success","result":"PASS"}'
        self.assertEqual(native.summarize(events,0,"ds"),("PASS",{}))
        with self.assertRaises(RuntimeError):
            native.summarize(events,0,"other")

    def test_mixed_roles_account_by_runtime(self):
        job=dict(self.inspection_job(),native_roles={"plan":"wb-cn-native","review":"wb-intl-native"})
        def route(channel,*args):
            self.calls.append(channel)
            return self.inspect_fake(*args)
        with patch.object(native,"workbuddy",route), patch.object(native,"launch",self.inspect_fake):
            row=run(self.folder,job,limit=3)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual(self.calls,["wb-cn","wb-intl"])
        events=json.loads((self.folder/"attempts.json").read_text())
        self.assertEqual([r["route"].split("/")[0] for r in events],["wb-cn","doubao","wb-intl"])

    def test_private_compatibility_gate_repairs_before_review(self):
        job=dict(self.inspection_job(),compatibility_check=[sys.executable,"-c",
                 "from pathlib import Path as P;import sys;sys.exit(0 if P('mod').read_text()=='good' else 63)"],
                 exit_hints={"63":"prior behavior changed"})
        def team(work,model,prompt,timeout):
            if "prior behavior changed" in prompt:
                self.assertEqual((work/"mod").read_text(),"only new test passes")
                (work/"mod").write_text("good")
                return "fixed",{"Edit":1}
            result=self.inspect_fake(work,model,prompt,timeout)
            if "scout evidence" in prompt and "prior behavior changed" not in prompt:
                (work/"mod").write_text("only new test passes")
            return result
        with patch.object(native,"launch",team):
            row=run(self.folder,job,limit=4)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual(row["attempts"],4)
        self.assertEqual(row["repairs"],1)
        proof=json.loads((self.folder/"module-evidence.json").read_text())
        self.assertEqual(proof["compatibility"]["exit_code"],0)

    def test_preserve_scout_original_sequence(self):
        self.assertTrue(native.preserves_lines("a\nb", "a\nnew\nb"))
        self.assertFalse(native.preserves_lines("a\nb", "a\nnew"))
        self.assertFalse(native.preserves_lines("a\nb", "b\na"))

    def test_missing_host_program_costs_zero_worker_launches(self):
        missing = [str(self.folder/"missing-host-393.exe")]
        cases = [dict(check=missing),dict(compatibility_check=missing),
                 dict(worker_acceptance=dict(min_cases=2,check=missing)),
                 dict(local_checks=[dict(name="lint",argv=missing,success="ok")],local_files={})]
        for idx,change in enumerate(cases):
            folder=self.folder/f"run-preflight-{idx}"
            folder.mkdir()
            with self.subTest(idx=idx), patch.object(native,"launch",return_value=("ok",{})) as worker:
                result=run(folder,dict(self.job,**change),limit=4)
                self.assertEqual(result["status"],"BLOCKED")
                self.assertEqual(result["attempts"],0)
                self.assertIn("check command unavailable",result["reason"])
                self.assertNotIn("missing-host",result["reason"])
                worker.assert_not_called()

    def test_start_failure_does_not_bill_repair_or_blame_output(self):
        from agenthub_orchestration.lean_schedule import Schedule
        info=dict(status="START_FAILED",exit_code=127)
        with patch.object(native,"launch",self.fake),patch.object(native,"verify",return_value=info):
            result=run(self.folder,self.job,limit=3)
        self.assertEqual(result["status"],"BLOCKED")
        self.assertEqual(len(self.calls),1)
        stats=Schedule(self.folder.parent/"cooldown.sqlite").stats()
        self.assertEqual(sum(row["checked_outputs"] for row in stats),0)

    def interrupt_candidate_copy(self, repair=False):
        original=native.materialize
        def interrupted(root,data):
            if root==self.folder/"candidate" and data["mod"]=="good":
                original(root,{"mod":"incomplete"})
                raise KeyboardInterrupt
            original(root,data)
        def implement(work,model,prompt,timeout):
            result=self.fake(work,model,prompt,timeout)
            if not repair:
                (work/"mod").write_text("good")
            return result
        with patch.object(native,"launch",implement),patch.object(native,"materialize",interrupted):
            with self.assertRaises(KeyboardInterrupt):
                run(self.folder,self.job,limit=3 if repair else 2)

    def test_resume_interrupted_candidate_copy(self):
        self.interrupt_candidate_copy()
        self.assertFalse((self.folder/"module-evidence.json").exists())
        with patch.object(native,"launch",self.fake):
            result=run(self.folder)
            self.assertEqual(result["status"],"CHECK_EXIT_ZERO",result)
            self.assertEqual(run(self.folder),result)
        self.assertEqual((result["repairs"],result["attempts"],len(self.calls)),(0,2,2))
        self.assertEqual((self.folder/"candidate/mod").read_text(),"good")
        self.assertTrue((self.folder/"verify-0.json").exists())
        self.assertTrue((self.folder/"review-0.json").exists())
        self.assertNotIn("pending",json.loads((self.folder/"native.json").read_bytes()))

    def test_resume_interrupted_repair_copy(self):
        self.interrupt_candidate_copy(repair=True)
        with patch.object(native,"launch",self.fake):
            result=run(self.folder)
        self.assertEqual(result["status"],"CHECK_EXIT_ZERO",result)
        self.assertEqual((result["repairs"],result["attempts"],len(self.calls)),(1,3,3))
        self.assertTrue((self.folder/"review-1.json").exists())
        self.assertTrue((self.folder/"verify-1.json").exists())

    def test_changed_staged_output_never_runs(self):
        self.interrupt_candidate_copy()
        state_file=self.folder/"native.json"
        state=json.loads(state_file.read_bytes())
        self.assertNotIn("not shared",json.dumps(state))
        state["pending"]["mod"]="different"
        state_file.write_text(json.dumps(state))
        with patch.object(native,"launch") as worker,patch.object(native,"verify") as check:
            self.assertEqual(run(self.folder)["status"],"BLOCKED")
            worker.assert_not_called()
            check.assert_not_called()
        self.assertEqual((self.folder/"candidate/mod").read_text(),"incomplete")

    def test_unconfirmed_attempt_never_publishes_staged_output(self):
        self.interrupt_candidate_copy()
        path=self.folder/"attempts.json"
        events=json.loads(path.read_bytes())
        events[-1]["status"]="started"
        path.write_text(json.dumps(events))
        with patch.object(native,"launch") as worker,patch.object(native,"verify") as check:
            self.assertEqual(run(self.folder)["status"],"BLOCKED")
            worker.assert_not_called()
            check.assert_not_called()
        self.assertEqual((self.folder/"candidate/mod").read_text(),"incomplete")
