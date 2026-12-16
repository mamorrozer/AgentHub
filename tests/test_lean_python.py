import sys
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_economy as econ, lean_submit as submit, lean_native
from agenthub_orchestration.lean import run

OLD = """import unittest
import lib
class Test(unittest.TestCase):
    def test_normal(self):
        self.assertEqual(lib.f(1),1)
"""
NEW = OLD.replace("normal","negative").replace("f(1)","f(-1)")


class PythonSubmit(unittest.TestCase):
    def setUp(self):
        self.root=pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.spec=dict(goal="mathematical absolute value with regression for negative inputs",
                       sources=["src/lib.py"],regression="tests/old.py",test="tests/new.py")
        (self.root/"src").mkdir()
        (self.root/"tests").mkdir()
        (self.root/"src/lib.py").write_text("def f(x): return x")
        (self.root/"tests/old.py").write_text(OLD)
        self.job=submit.prepare(self.spec,"preserve interface",self.root)

    def test_real_validation_and_resume(self):
        folder=self.root/"run-job"
        folder.mkdir()
        def edit(work,*args):
            (work/"tests/new.py").write_text(NEW)
            (work/"src/lib.py").write_text("def f(x): return abs(x)")
            return "ok",{}
        with patch.object(lean_native,"launch",side_effect=edit) as worker:
            row=run(folder,self.job,limit=2)
            self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
            item=submit.receipt(folder,row)
            self.assertEqual((item["tests"],item["skipped"],item["changed"]),(2,0,2))
            self.assertFalse(item["reviewed"])
            self.assertEqual(run(folder),row)
            worker.assert_called_once()

    def test_empty_skipped_failed_and_lost_original_cannot_pass(self):
        for code in ("",NEW.replace("class Test","@unittest.skip('empty')\nclass Test"),NEW):
            (self.root/"tests/new.py").write_text(code)
            result=subprocess.run(self.job["check"],cwd=self.root,capture_output=True)
            self.assertNotEqual(result.returncode,0)
        (self.root/"tests/new.py").write_text(OLD)
        (self.root/"tests/old.py").write_text("")
        self.assertNotEqual(subprocess.run(self.job["check"],cwd=self.root,capture_output=True).returncode,0)

    def test_scope_and_capabilities(self):
        for update in (dict(sources=["../lib.py"]),dict(sources=["tests/extra.py"]),
                       dict(test="tests/old.py"),dict(independent=True),dict(regression=None)):
            with self.assertRaises(ValueError):
                submit.prepare(dict(self.spec,**update),"plan",self.root)

    def test_shadow_and_rejections(self):
        risk=dict(self.spec,goal="atomic public API")
        self.assertEqual(econ.shadow(risk,"SINGLE")["route"],"DIRECT")
        mechanical=dict(self.spec,sources=["a.cpp","b.cpp"],goal="rename",test="tests/t.cpp")
        self.assertEqual(econ.shadow(mechanical,"TEAM")["route"],"SINGLE")
        self.assertEqual(econ.shadow(dict(mechanical,independent=True),"TEAM")["route"],"TEAM")
        folder=self.root/"run-test"
        folder.mkdir()
        (folder/"request.json").write_text(json.dumps({"job":self.job}))
        (folder/"summary.json").write_text(json.dumps(dict(status="BLOCKED",reason="request cap",attempts=2)))
        metrics=dict(uncached_plus_output=100,seconds=1)
        comparison=dict(direct=metrics,delegated=metrics)
        econ.learn(self.root,folder.name,"a"*32,"b"*32,comparison,False,takeover=True)
        self.assertEqual(econ.decide(self.spec,"SINGLE",self.root)["route"],"DIRECT")
        cpp=dict(self.spec,test="tests/t.cpp",sources=["a.cpp"])
        self.assertEqual(econ.decide(cpp,"SINGLE",self.root)["route"],"SINGLE")
        with self.assertRaises(ValueError):
            econ.learn(self.root,folder.name,"a"*32,"b"*32,comparison,True)
        stats=econ.run_stats(self.root)
        self.assertEqual(stats["blocked"],{"budget":1})
        self.assertEqual(stats["comparisons"],{"takeover":1})
        self.assertEqual(stats["attempts_recorded"],2)

    def test_run_counts_do_not_hide_missing_outcomes(self):
        for i in range(3):
            folder=self.root/f"run-{i}"
            folder.mkdir()
            (folder/"request.json").write_text("{}")
        (self.root/"run-0/summary.json").write_text('{"status":"CHECK_EXIT_ZERO"}')
        (self.root/"run-0/delivery.json").write_text('{"status":"BLOCKED","reason":"timeout"}')
        (self.root/"run-1/summary.json").write_text("{")
        stats=econ.run_stats(self.root)
        self.assertEqual(stats["statuses"],dict(DELIVERY_BLOCKED=1,UNREADABLE=1,NO_SUMMARY=1))
        self.assertEqual(stats["blocked"],{"timeout":1})

    def test_missing_new_suite_repaired_with_previous_edits(self):
        folder=self.root/"run-incomplete"
        folder.mkdir()
        prompts=[]
        def edit(work,model,prompt,timeout):
            prompts.append(prompt)
            if len(prompts)==1:
                (work/"src/lib.py").write_text("def f(x): return abs(x)\n")
            else:
                self.assertIn("abs(x)",(work/"src/lib.py").read_text())
                self.assertIn("缺少",prompt)
                (work/"tests/new.py").write_text(NEW)
            return "done",{}
        with patch.object(lean_native,"launch",side_effect=edit):
            row=run(folder,self.job,limit=2)
            self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
            self.assertEqual(row["repairs"],1)
            self.assertEqual(submit.receipt(folder,row)["tests"],2)
            self.assertEqual(run(folder)["status"],"CHECK_EXIT_ZERO")
        self.assertEqual(len(prompts),2)
        self.assertIn("old.py",prompts[0])
        self.assertIn("-p new.py",prompts[0])

    def test_missing_suite_never_extends_budget(self):
        for cap,limit in ((0,2),(1,1),(1,2)):
            folder=self.root/f"run-incomplete-{cap}-{limit}"
            folder.mkdir()
            with patch.object(lean_native,"launch",return_value=("done",{})) as worker:
                row=run(folder,dict(self.job,max_repairs=cap),limit=limit)
                self.assertNotEqual(row["status"],"CHECK_EXIT_ZERO")
                self.assertEqual(worker.call_count,min(limit,cap+1))
                self.assertFalse((folder/"module-evidence.json").exists())

    def test_interrupted_draft_checked_before_launch(self):
        folder=self.root/"run-interrupted"
        folder.mkdir()
        write=lean_native.atomic_write_json
        def stop_after_checkpoint(path,data):
            write(path,data)
            if path.name=="native.json" and data.get("draft"):
                raise KeyboardInterrupt
        with patch.object(lean_native,"launch",return_value=("done",{})), \
             patch.object(lean_native,"atomic_write_json",side_effect=stop_after_checkpoint):
            with self.assertRaises(KeyboardInterrupt):
                run(folder,self.job,limit=2)
        self.assertFalse((folder/"candidate"/"src/lib.py").exists())
        (folder/"draft-0.json").write_text("{}")
        with patch.object(lean_native,"launch") as worker:
            result=run(folder)
            worker.assert_not_called()
            self.assertIn("draft changed",result["reason"])

    def finished(self):
        folder=self.root/".agenthub-lean"/"run-receipt"
        folder.mkdir(parents=True)
        def edit(work,*args):
            (work/"tests/new.py").write_text(NEW)
            (work/"src/lib.py").write_text("def f(x): return abs(x)")
            return "ok",{}
        with patch.object(lean_native,"launch",side_effect=edit):
            row=run(folder,dict(self.job,economy={"selected":"SINGLE"}),limit=2)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        (folder/"delivery.json").write_text(json.dumps(submit.receipt(folder,row)))
        return folder,row

    def test_both_patches_checked_before_review(self):
        folder,row=self.finished()
        for name in ("production.patch","review.patch"):
            path=folder/name
            original=path.read_bytes()
            path.write_text("obsolete")
            with self.subTest(name=name),self.assertRaisesRegex(ValueError,"patch"):
                submit.receipt(folder,row)
            path.write_bytes(original)
        self.assertIn("abs(x)",submit.receipt(folder,row)["production"])

    def test_resume_replaces_stale_success_without_launching(self):
        from agenthub_orchestration import lean
        folder,row=self.finished()
        path=folder/"candidate/src/lib.py"
        original=path.read_bytes()
        path.write_text("stale")
        with patch.object(pathlib.Path,"home",return_value=self.root), \
             patch.object(sys,"argv",["lean","--resume",folder.name]), \
             patch.object(lean_native,"launch") as worker,patch("builtins.print"):
            self.assertNotEqual(lean.main(),0)
            delivery=json.loads((folder/"delivery.json").read_bytes())
            self.assertEqual(delivery["status"],"BLOCKED")
            self.assertNotIn("production",delivery)
            self.assertEqual(json.loads((folder/"last-response.txt").read_bytes()),delivery)
            path.write_bytes(original)
            self.assertEqual(lean.main(),0)
            self.assertEqual(json.loads((folder/"delivery.json").read_bytes())["status"],"CHECK_EXIT_ZERO")
            worker.assert_not_called()

    def test_large_patch_points_lead_to_production_lines_not_test_volume(self):
        folder=self.root/"run-large"
        folder.mkdir()
        def edit(work,*args):
            (work/"tests/new.py").write_text(NEW+"# tests\n"*400)
            (work/"src/lib.py").write_text("def f(x): return abs(x)\n"+"# detail\n"*160)
            return "ok",{}
        with patch.object(lean_native,"launch",side_effect=edit):
            row=run(folder,self.job,limit=1)
        item=submit.receipt(folder,row)
        self.assertEqual(item["final_review"],"REQUIRED")
        self.assertTrue(item["patches_verified"])
        self.assertEqual(item["production"],"see production.patch")
        self.assertEqual(item["production_files"],1)
        self.assertEqual(item["review_index"],[dict(path="src/lib.py",added=161,removed=1,lines=[1])])
        self.assertNotIn("detail",json.dumps(item))
        self.assertLess(len(json.dumps(item)),1100)

    def test_original_suite_cannot_make_broken_code_pass_new_suite(self):
        # The baseline test leaves a monkey patch active after its last assertion.
        (self.root/"tests/old.py").write_text(OLD+"\n        lib.f = abs\n")
        (self.root/"tests/new.py").write_text(NEW)
        result=subprocess.run(self.job["check"],cwd=self.root,capture_output=True)
        self.assertNotEqual(result.returncode,0)
        self.assertIn(b"AssertionError",result.stderr)

    def test_baseline_side_effect_does_not_cause_spurious_repair(self):
        (self.root/"src/lib.py").write_text("def f(x): return abs(x)\n")
        (self.root/"tests/old.py").write_text(OLD+"\n        lib.f = lambda x: 100\n")
        (self.root/"tests/new.py").write_text(NEW)
        result=subprocess.run(self.job["check"],cwd=self.root,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(result.stderr.count(b"Ran 1 test"),2)

    def test_early_exit_does_not_count_as_a_completed_suite(self):
        (self.root/"tests/new.py").write_text("raise SystemExit(0)\n")
        result=subprocess.run(self.job["check"],cwd=self.root,capture_output=True)
        self.assertNotEqual(result.returncode,0)

    def test_zero_exit_without_suite_completion_is_rejected(self):
        (self.root/"tests/new.py").write_text("import os\nos._exit(0)\n")
        result=subprocess.run(self.job["check"],cwd=self.root,capture_output=True)
        self.assertNotEqual(result.returncode,0)
        self.assertIn(b"new.py",result.stderr)
