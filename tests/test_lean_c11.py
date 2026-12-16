import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_native, lean_submit
from agenthub_orchestration.lean import run

HEADER = "libs/read/include/read/get.h"
SOURCE = "libs/read/src/get.c"
IMPL = '#include "read/get.h"\nint get(int n) { return n; }\n'
TEST = """#include <stdio.h>
#include "read/get.h"
int main(void) {
    for(int i=0;i<12;i++){
        if(get(i)!=i) return 1;
        printf("AH_CASE c%d PASS\\n",i);
    }
    return 0;
}
"""


class C11Submit(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.spec = dict(goal="bounded module",headers=[HEADER],sources=[SOURCE],
                         context=["libs/read/src/keep.c"],regression="tests/original.c",
                         test="tests/check.c",independent=True)
        for name,code in (("tests/original.c","int keep(void); int main(void){return keep();}"),
                          ("libs/read/src/keep.c","int keep(void){return 0;}")):
            path=self.root/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(code)
        self.job=lean_submit.prepare(self.spec,"api",self.root)
        self.folder=self.root/"run-host"
        self.folder.mkdir()
        self.calls=[]

    def write(self,work,model,prompt,timeout):
        self.calls.append("edit")
        lean_native.materialize(work,{HEADER:"int get(int n);\n",SOURCE:IMPL,"tests/check.c":TEST})
        return "ok",{}

    def review(self,channel,model,prompt,timeout):
        self.calls.append("review")
        self.assertIn("AH_CASE",prompt)
        self.assertIn("int get(",prompt)
        self.assertNotIn("int keep(void){return 0;}",prompt)
        return '{"verdict":"PASS","reason":"ok"}'

    def execute(self,cap=2):
        with patch.object(lean_native,"launch",self.write):
            return run(self.folder,self.job,limit=cap,call=self.review)

    def test_scoped_paths(self):
        self.assertNotIn(HEADER,self.job["inputs"])
        self.assertIn("-Ilibs/read/include",self.job["check"][-1])
        for changes in (dict(headers=["lib/../a.h"]),dict(sources=["-O1.c"]),dict(sources=["api;false.c"]),
                        dict(sources=["tests/prod.c"]),dict(context=["missing.c"]),
                        dict(test="tests/original.c"),dict(regression=None)):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                lean_submit.prepare(dict(self.spec,**changes),"api",self.root)

    def test_review_and_resume(self):
        self.job["check"]=[sys.executable,"-c","print('AH_NEW_SUITE');[print('AH_CASE',i,'PASS') for i in range(12)]"]
        row=self.execute()
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        result=lean_submit.receipt(self.folder,row)
        self.assertEqual((result["reviewed"],result["matrix"],result["hardware"]),(True,12,"NOT_RUN"))
        self.assertGreater(result["sum_seconds"]["checks"],0)
        self.assertEqual(self.execute(),row)
        self.assertEqual(lean_submit.receipt(self.folder,row)["sum_seconds"],result["sum_seconds"])
        self.assertEqual(self.calls,["edit","review"])

    def test_old_passes_cannot_mask_empty_new_suite(self):
        self.job.update(max_repairs=0,check=[sys.executable,"-c",
            "[print('AH_CASE',i,'PASS') for i in range(12)];print('AH_NEW_SUITE')"])
        self.assertEqual(self.execute()["status"],"FAILED")
        self.assertEqual(self.calls,["edit"])

    def test_c11_single_not_implicitly_reviewed(self):
        self.job.update(mode="SINGLE",workers=["doubao-dsflash"],
                        check=[sys.executable,"-c","print('AH_NEW_SUITE');[print('AH_CASE',i,'PASS') for i in range(10)]"])
        item=lean_submit.receipt(self.folder,self.execute(1))
        self.assertEqual(item["matrix"],10)
        self.assertFalse(item["reviewed"])
        self.assertEqual(self.calls,["edit"])

    def test_team_reserves_review(self):
        self.assertEqual(self.execute(1)["status"],"BLOCKED")
        self.assertEqual(self.calls,[])

    @unittest.skipUnless(os.name=="nt" and shutil.which("wsl.exe"),"Windows WSL host required")
    def test_real_gcc_and_no_heap(self):
        self.write(self.root,"","",0)
        def compile_host():
            return subprocess.run(self.job["check"],cwd=self.root,capture_output=True,timeout=60)
        result=compile_host()
        self.assertEqual(result.returncode,0,result.stderr[-900:])
        self.assertEqual(result.stdout.count(b"AH_CASE"),12)
        (self.root/SOURCE).write_text(IMPL+"\n#include <stdlib.h>\nvoid *bad(void){ return malloc(32); }\n")
        result=compile_host()
        self.assertNotEqual(result.returncode,0)
        self.assertIn(b"heap symbol:",result.stdout)

    def test_old_log_cannot_supply_new_suite_marker(self):
        self.job.update(max_repairs=0,check=[sys.executable,"-c",
            "print('old: AH_NEW_SUITE');[print('AH_CASE',i,'PASS') for i in range(12)];print('AH_NEW_SUITE')"])
        self.assertEqual(self.execute()["status"],"FAILED")

    def test_failed_suite_reports_groups_even_with_nonzero_exit(self):
        self.job.update(max_repairs=0,check=[sys.executable,"-c",
            "print('AH_NEW_SUITE');[print('AH_CASE',i,'PASS') for i in range(10)];"
            "print('AH_CASE edge.private FAIL');exit(1)"])
        result=self.execute()
        self.assertEqual(result["status"],"FAILED")
        self.assertIn('"edge": 1',result["reason"])
        self.assertNotIn("private",result["reason"])

    def test_c11_missing_public_test_keeps_wb_review(self):
        self.job["check"]=[sys.executable,"-c","print('AH_NEW_SUITE');[print('AH_CASE',i,'PASS') for i in range(10)]"]
        def incomplete(work,model,prompt,timeout):
            if not self.calls:
                self.calls.append("draft")
                lean_native.materialize(work,{HEADER:"int get(int n);\n",SOURCE:IMPL})
            else:
                self.calls.append("repair")
                self.assertEqual((work/SOURCE).read_text(),IMPL)
                self.assertIn("tests/check.c",prompt)
                (work/"tests/check.c").write_text(TEST)
            return "done",{}
        with patch.object(lean_native,"launch",side_effect=incomplete):
            row=run(self.folder,self.job,limit=3,call=self.review)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        item=lean_submit.receipt(self.folder,row)
        self.assertEqual(self.calls,["draft","repair","review"])
        self.assertEqual((item["matrix"],item["repairs"],item["reviewed"]),(10,1,True))
