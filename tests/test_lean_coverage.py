import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_native, lean_submit as submit
from agenthub_orchestration.lean import run
from agenthub_orchestration.lean_verify import coverage_command, coverage_result


class ChangeCoverage(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.spec = dict(goal="increment", sources=["src/a.cpp"],
                         test="tests/new.cpp",regression="tests/old.cpp")
        for n, value in (("src/a.cpp","int f(int n){return n;}\n"),
                         ("tests/old.cpp","int main(){return 0;}\n")):
            (self.root/n).parent.mkdir()
            (self.root/n).write_text(value)
        self.folder = self.root/"run-job"
        self.folder.mkdir()
        self.job = submit.prepare(self.spec,"API",self.root)
        self.job.pop("worker_acceptance")
        self.job.update(mode="SINGLE",coverage_check=coverage_command(self.spec))

    def test_only_changed_executable_production_lines_count(self):
        old = {"a.cpp":"// old\nvoid f() {}\nint x;\n"}
        new = {"a.cpp":"// new\nvoid f() {++x;}\nint x;\n","tests/b.cpp":"int main(){}"}
        rows = ["FILE tests/b.cpp","1 1","FILE a.cpp","1 1","2 0","3 1"]
        miss = coverage_result(old,new,rows)
        self.assertEqual(miss["locations"],["a.cpp:2"])
        self.assertEqual(miss["status"],"MISS")
        self.assertEqual(coverage_result(old,new,rows+["2 1","2 1"]),dict(status="HIT",hit=1,measured=1))
        self.assertEqual(coverage_result(old,new,[])["status"],"NO_LINES")
        with self.assertRaises(ValueError):
            coverage_command(dict(self.spec,test="tests/foo;bar.cpp"))

    def test_template_without_line_table(self):
        rows = ["FILE tests/t.cpp","2 1"]
        code = {"include/t.hpp":"template<class T> int f(T t){return t;}",
                "tests/t.cpp":'#include "t.hpp"\nint main() { /* TODO */ return 0; }'}
        self.assertEqual(coverage_result({}, code, rows)["status"],"MISS")
        self.assertEqual(coverage_result({}, code, [])["status"],"NO_LINES")
        code["tests/t.cpp"] = 'static_assert(sizeof(int)>1); int main(){ return 0; }'
        self.assertEqual(coverage_result({}, code, rows)["status"],"NO_LINES")

    def exercise(self, repair=True, native=False, alter=False, unavailable=False):
        prompts = []
        if not native:
            self.job["check"] = [sys.executable,"-c","pass"]
            script = ("raise SystemExit(127)" if unavailable else
                      "from pathlib import Path; print('FILE src/a.cpp'); "
                      "print('1', int('f(1)' in Path('tests/new.cpp').read_text()))")
            self.job["coverage_check"] = [sys.executable,"-c",script]
        self.job["max_repairs"] = int(repair)
        def edit(work, model, prompt, timeout):
            prompts.append(prompt)
            if len(prompts)==1:
                (work/"src/a.cpp").write_text("int f(int n){return n+1;}\n")
                (work/"tests/new.cpp").write_text("int main(){return 0;}\n")
            else:
                self.assertIn("UNEXERCISED_CHANGE",prompt)
                self.assertIn("tests/new.cpp",prompt)
                if alter:
                    (work/"src/a.cpp").write_text("int f(int n){return 0;}\n")
                (work/"tests/new.cpp").write_text("int f(int); int main(){return f(1)!=2;}\n")
            return "ok",{}
        with patch.object(lean_native,"launch",side_effect=edit):
            result = run(self.folder,self.job,limit=1+int(repair))
            self.assertEqual(run(self.folder)["status"],result["status"])
        return result, len(prompts)

    def test_no_budget_no_extra_call(self):
        row,n = self.exercise(repair=False)
        self.assertEqual((row["status"],n),("FAILED",1))
        self.assertIn("UNEXERCISED_CHANGE",row["reason"])
        self.assertFalse((self.folder/"module-evidence.json").exists())

    def test_missing_tool_is_not_a_worker_error(self):
        row,n = self.exercise(unavailable=True)
        self.assertEqual(n,1)
        self.assertEqual(submit.receipt(self.folder,row)["new_test_lines"]["status"],"UNAVAILABLE")

    def test_repair_and_receipt_reject_zero_coverage(self):
        row,n = self.exercise()
        self.assertEqual((row["status"],n),("CHECK_EXIT_ZERO",2))
        self.assertEqual(submit.receipt(self.folder,row)["new_test_lines"]["hit"],1)
        evidence=self.folder/"module-evidence.json"
        proof=json.loads(evidence.read_bytes())
        proof["coverage"]["hit"]=0
        evidence.write_text(json.dumps(proof))
        with self.assertRaises(ValueError):
            submit.receipt(self.folder,row)

    def test_test_only_repair_preserves_production(self):
        row,n = self.exercise(alter=True)
        self.assertEqual(row["status"],"BLOCKED")
        self.assertIn("test-only",row["reason"])

    @unittest.skipUnless(os.name=="nt" and shutil.which("wsl.exe"), "requires WSL GCC and gcov")
    def test_real_gcov_rejects_empty_new_test_then_rechecks_repair(self):
        row,n = self.exercise(native=True)
        self.assertEqual((row["status"],n),("CHECK_EXIT_ZERO",2),row)
        self.assertEqual(submit.receipt(self.folder,row)["new_test_lines"]["status"],"HIT")
