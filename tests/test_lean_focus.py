from contextlib import chdir, redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_submit as submit
from agenthub_orchestration.lean_focus import focus, stamp, test_excerpt as excerpt


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(chdir(self.root))
        for n in ("src", "tests"):
            Path(n).mkdir()
        self.spec = dict(goal="fix parse",sources=["src/mod.py"],
                         regression="tests/base.py",test="tests/new.py")
        Path("brief.json").write_text(json.dumps(self.spec))
        self.path = Path("src/mod.py")
        self.path.write_text("def parse(x):\n    return x\n"+"\n"*30+"private_tail=0\n")
        Path("tests/base.py").write_text("def test_previous():\n    pass\n# old_content_do_not_copy\n")
        self.job = submit.prepare(self.spec,"strategy",self.root)

    def preview(self, *args):
        with patch.object(submit.subprocess,"Popen") as launch, redirect_stdout(io.StringIO()) as text:
            self.assertEqual(submit.main(["brief.json","--focus","parse",*args]),0)
            launch.assert_not_called()
            return json.loads(text.getvalue())

    def test_focus_always_local_even_with_an_explicit_mode(self):
        row = self.preview("--mode","single","--prove-fix")
        self.assertEqual(row["attempts"],0)
        self.assertEqual(row["status"],"SINGLE")
        view = row["focus"]
        self.assertIn("return x",view["snippet"])
        self.assertEqual(view["file"],"src/mod.py")
        self.assertNotIn("old_content",str(row))
        self.assertNotIn("private_tail",str(row))
        self.assertEqual(view["symbol"],"parse")
        self.assertEqual(view["line"],1)
        self.assertIn("test_previous",str(view["regression"]))
        self.assertEqual(row["snapshot"],self.preview("--mode","single","--prove-fix")["snapshot"])
        self.assertNotEqual(row["snapshot"],self.preview("--mode","single")["snapshot"])
        self.assertEqual(self.preview()["status"],"DIRECT")

    def test_drift_blocks_before_spending(self):
        original = self.preview("--mode","single")["snapshot"]
        Path("tests/base.py").write_text("different regression")
        with self.assertRaisesRegex(SystemExit,"2"),redirect_stderr(io.StringIO()) as err, \
                patch.object(submit.subprocess,"Popen") as proc:
            try:
                submit.main(["brief.json","--expect",original,"--mode","single","--strategy","plan"])
            finally:
                proc.assert_not_called()
                self.assertIn("changed",err.getvalue())

    def test_stamp_includes_inputs_goal_scope_and_build(self):
        original = stamp(self.job)
        for change in (dict(ctest={"original":"content"}),dict(goal="new"),
                       dict(tasks={"other":"change"}),dict(inputs={}),dict(baseline_test="alt")):
            self.assertNotEqual(original,stamp(dict(self.job,**change)))
        self.assertEqual(original,stamp(dict(self.job,leader_plan={"strategy":"adjust"})))

    def test_local_approval_changes_invalidate_preview_without_exposing_private_files(self):
        Path("local.py").write_text("secret_gate_value")
        checks = dict(files=["local.py"],checks=[dict(name="local",argv=["python","local.py"],
                                                     success="ok")])
        Path("gate.json").write_text(json.dumps(checks))
        before = self.preview("--gates","gate.json")
        self.assertNotIn("secret_gate_value",str(before))
        Path("local.py").write_text("changed")
        self.assertNotEqual(before["snapshot"],self.preview("--gates","gate.json")["snapshot"])
        self.assertNotEqual(before["snapshot"],self.preview()["snapshot"])

    def test_reject_untrusted_or_ambiguous_matches(self):
        for name in ("../x","a.*","", "parse()", "a"*100):
            with self.assertRaises(ValueError):
                focus(self.job,name)
        self.assertEqual(focus(self.job,"not_present")["status"],"NOT_FOUND")
        self.job["inputs"]["src/mod.py"] *= 2
        self.assertEqual(focus(self.job,"parse")["status"],"AMBIGUOUS")

    def test_bound_long_and_ambiguous_cpp(self):
        job = dict(tasks={"include/q.hpp":"edit","tests/new.cpp":"test"},
                   baseline_test="tests/old.cpp",
                   inputs={"tests/old.cpp":"// hidden sentinel\n",
                           "include/q.hpp":"// push(a)\nvoid push(int v);\n"
                           "bool push(int v) {\n  int result=0;\n"+"x"*30000+"\n}"})
        view = focus(job,"push")
        self.assertEqual(view["line"],3)
        self.assertLess(len(view["snippet"]),1650)
        self.assertTrue(view["clipped"])
        self.assertNotIn("sentinel",str(view))
        job["inputs"]["include/q.hpp"] += "\nbool push(double v) {return false;}"
        self.assertEqual(focus(job,"push")["status"],"AMBIGUOUS")

    def test_test_excerpt_is_advisory_bounded_and_cannot_select_unrelated_files(self):
        text = ("void test_edge() {\n  push(q);\n  EV_ASSERT_EQ(q.size(),1);\n}\n"
                "void test_ok() { }\n" + "\n"*20 + "// unrelated\n")
        view = excerpt("tests/new.cpp",text,3)
        self.assertIn("test_edge",str(view))
        self.assertIn("EV_ASSERT",str(view))
        self.assertNotIn("unrelated",str(view))
        self.assertLess(len(json.dumps(view)),1250)
        self.assertNotIn("snippet",excerpt("tests/new.cpp",text,500))
        self.assertNotIn("snippet",excerpt("tests/new.cpp",text,0))
        self.assertNotIn("snippet",excerpt("tests/new.cpp",text,None))

    def test_large_index_and_single_line_budget(self):
        text = "def test_foo():\n    " + "x"*125000
        result = excerpt("tests/new.py",text,2)
        self.assertEqual(result["index"],"TOO_LARGE")
        self.assertEqual(result["lines"],2)
        self.assertLess(len(result["snippet"]),300)

    def test_no_launch_on_changed_review_scope_or_requirement(self):
        before = self.preview("--mode","single","--prove-fix")
        for args in (["--mode","single"],["--mode","single","--prove-fix","--external-verification"]):
            with patch.object(submit.subprocess,"Popen") as launch,redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    submit.main(["brief.json","--strategy","p","--expect",before["snapshot"],*args])
                launch.assert_not_called()

    def test_matching_submission_reuses_inputs_and_drops_preview_text(self):
        args = ["--mode","single","--prove-fix"]
        before = self.preview(*args)
        with patch.object(Path,"home",return_value=self.root), \
                patch.object(submit.subprocess,"Popen") as launch, redirect_stdout(io.StringIO()):
            launch.return_value.pid = 39
            self.assertEqual(submit.main(["brief.json","--strategy","p","--expect",before["snapshot"],*args]),0)
            launch.assert_called_once()
        request, = (self.root/".agenthub-lean").glob("run-*/request.json")
        job = json.loads(request.read_bytes())["job"]
        self.assertEqual(job["economy"]["snapshot"],before["snapshot"])
        for key in ("selection","selected","route","shadow","stage"):
            self.assertEqual(job["economy"][key],before[key])
        self.assertEqual(before["selection"],"manual")
        self.assertEqual(before["route"],"DIRECT")
        self.assertEqual(before["selected"],"SINGLE")
        self.assertNotIn("focus",job["economy"])
        self.assertNotIn("snippet",str(job["leader_plan"]))

    def test_manual_matching_recommendation_never_counted_as_auto(self):
        from agenthub_orchestration.lean_economy import run_stats
        for i,origin in enumerate(("auto","manual",None)):
            folder = self.root/f"run-{i}"
            folder.mkdir()
            plan = dict(route="SINGLE",selected="SINGLE",selection=origin,
                        stage="candidate",shadow={"route":"DIRECT"})
            job=dict(mode="SINGLE",harness="native",economy=plan)
            (folder/"request.json").write_text(json.dumps(dict(job=job)))
        result = run_stats(self.root)
        self.assertEqual(result["unclassified_runs"],1)
        self.assertEqual([(d["selection"],d["runs"]) for d in result["decisions"]],
                         [("auto",1),("manual",1)])
        self.assertEqual(result["statuses"],{"NO_SUMMARY":3})

    def test_preview_cannot_silently_become_a_manual_run(self):
        self.spec["goal"] = "handle a longer scenario " * 5
        Path("brief.json").write_text(json.dumps(self.spec))
        before = self.preview()
        self.assertEqual(before["selection"],"auto")
        self.assertEqual(before["selected"],"SINGLE")
        with patch.object(submit.subprocess,"Popen") as launch,redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                submit.main(["brief.json","--mode","single","--expect",before["snapshot"],"--strategy","p"])
            launch.assert_not_called()
