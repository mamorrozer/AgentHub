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
