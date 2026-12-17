"""No provider calls. Real local handoff using a synthetic native candidate."""
from contextlib import chdir, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_apply as apply, lean_native, lean_submit as submit
from agenthub_orchestration.lean import run


CMAKE = ("# local-only-project-data\r\n"
         "function(add_example_test name file)\r\nendfunction()\r\n"
         "  add_example_test(test_old tests/test_old.cpp)\r\n")
REG = "  add_example_test(test_new tests/test_new.cpp)\r\n"
LOG = ("1/2 Test #1: test_old ..........   Passed    0.02 sec\n"
       "2/2 Test #2: test_new ..........   Passed    0.03 sec\n"
       "100% tests passed, 0 tests failed out of 2\n")


class Register(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root / "run-job"
        self.folder.mkdir()
        self.spec = dict(goal="change",sources=["src/sample.cpp"],regression="tests/test_old.cpp",
                         test="tests/test_new.cpp")
        self.build = self.root/"CMakeLists.txt"
        self.build.write_bytes(CMAKE.encode())
        for name in ("src/sample.cpp", "tests/test_old.cpp"):
            (self.root/name).parent.mkdir(exist_ok=True)
            (self.root/name).write_bytes(b"//original\n")

    def candidate(self):
        job = submit.prepare(self.spec,"api",self.root)
        job.pop("worker_acceptance")
        job.update(mode="SINGLE",check=[sys.executable,"-c","pass"])
        job["ctest"], plan = apply.bind_ctest(self.spec,self.root)

        def edit(work,model,prompt,timeout):
            self.assertFalse((work/"CMakeLists.txt").exists())
            self.assertNotIn("local-only-project-data",prompt)
            (work/"src/sample.cpp").write_text("void task() {}")
            (work/"tests/test_new.cpp").write_text("int main(){return 0;}")
            return "done", {}

        with patch.object(lean_native,"launch",side_effect=edit):
            row = run(self.folder,job,limit=1)
        report = submit.receipt(self.folder,row)
        self.assertEqual(report["ctest"],plan)
        (self.folder/"delivery.json").write_text(json.dumps(report))
        self.assertEqual(self.build.read_bytes(),CMAKE.encode())
        return report["review_id"]

    def handoff(self, key, log):
        return apply.handoff(self.folder,self.root,key,[sys.executable,"-c",f"print({log!r})"])

    def test_real_handoff_binds_both_names_and_preserves_crlf(self):
        key = self.candidate()
        preview = apply.handoff(self.folder,self.root)
        self.assertEqual(preview["ctest"]["insert"],REG.strip())
        self.assertIn("CMakeLists.txt",preview["files"])
        result = self.handoff(key,LOG)
        self.assertEqual(result["status"],"APPLIED",result)
        self.assertEqual(result["check"]["ctest_passed"],["test_old","test_new"])
        self.assertEqual(self.build.read_bytes(),(CMAKE+REG).encode())
        self.assertEqual(self.handoff(key,LOG)["status"],"ALREADY_APPLIED")

    def test_green_summaries_without_our_tests_rollback(self):
        key = self.candidate()
        for log in (LOG.replace("test_new","test_newer"),LOG.replace("test_old","other"),
                    LOG.replace("2/2","1/2"),LOG.replace("#2:","#1:"),
                    LOG.replace("out of 2","out of 3"),
                    LOG[:LOG.index("100%")]+"Ran 1 test in 0.1s\nOK",
                    LOG.replace("Passed","***Skipped"),LOG.replace("Passed","***Skipped",1),
                    "Ran 3 tests in 0.01s\nOK",
                    "100% tests passed, 0 tests failed out of 100"):
            result = self.handoff(key,log)
            self.assertEqual(result["status"],"ROLLED_BACK",result)
            if log.count("***Skipped") == 2:
                self.assertEqual(result["check"]["status"],"NO_TESTS_RAN")
                self.assertEqual(result["check"]["skipped"],2)
            else:
                self.assertEqual(result["check"]["status"],"UNVERIFIED")
            self.assertEqual(self.build.read_bytes(),CMAKE.encode())
            self.assertFalse((self.root/"tests/test_new.cpp").exists())
            self.assertEqual((self.root/"src/sample.cpp").read_bytes(),b"//original\n")

    def test_stale_registration_does_not_touch_sources(self):
        key = self.candidate()
        self.build.write_text("owner edits")
        with self.assertRaisesRegex(ValueError,"frozen inputs"):
            self.handoff(key,LOG)
        self.assertEqual(self.build.read_text(),"owner edits")
        self.assertEqual((self.root/"src/sample.cpp").read_bytes(),b"//original\n")

    def test_unsupported_or_ambiguous_cmake(self):
        for src in ("",CMAKE+CMAKE,CMAKE+REG,CMAKE.replace("add_example_test","add_executable"),
                    CMAKE.replace("function(","#function(")):
            with self.assertRaises(ValueError):
                apply.registration(src,self.spec["regression"],self.spec["test"])
        with self.assertRaises(ValueError):
            apply.registration(CMAKE,self.spec["regression"],"tests/run;cmd.cpp")

    def test_training_requires_project_proof_and_separate_scope(self):
        from agenthub_orchestration import lean_economy as econ
        key=self.candidate()
        totals=dict(direct=dict(uncached_plus_output=100, seconds=4),
                    delegated=dict(uncached_plus_output=40, seconds=5))
        def learn():
            econ.learn(self.root,self.folder.name,"a"*32,"b"*32,totals,True)
        with self.assertRaisesRegex(ValueError,"project application"):
            learn()
        self.handoff(key,LOG.replace("test_new","test_wrong"))
        with self.assertRaisesRegex(ValueError,"project application"):
            learn()
        self.handoff(key,LOG)
        learn()
        data=econ.routing_stats(self.root)
        self.assertEqual(data["by_stage"]["project_ctest"]["pairs"],1)
        spec=dict(self.spec,goal="change "*11)
        self.assertEqual(econ.decide(spec,"DIRECT",self.root)["route"],"DIRECT")
        self.assertEqual(econ.decide(spec,"DIRECT",self.root,ctest=True)["route"],"SINGLE")
        record,=self.folder.glob("apply-*.json")
        row=json.loads(record.read_bytes())
        row["check"]["ctest_passed"]=["test_old"]
        record.write_text(json.dumps(row))
        with self.assertRaisesRegex(ValueError,"project application"):
            learn()

    def test_preview_zero_dispatch(self):
        (self.root/"brief.json").write_text(json.dumps(self.spec))
        with chdir(self.root), redirect_stdout(io.StringIO()) as output, patch.object(submit.subprocess,"Popen") as proc:
            submit.main(["brief.json","--ctest","--explain","--mode","single"])
        proc.assert_not_called()
        data=json.loads(output.getvalue())
        self.assertEqual((data["attempts"],data["ctest"]["target"]),(0,"test_new"))
        self.assertNotIn("local-only-project-data",output.getvalue())
