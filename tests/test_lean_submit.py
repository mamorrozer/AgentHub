import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_submit as controller
from agenthub_orchestration.lean_lessons import lessons
from agenthub_orchestration.lean_native import digest


class Submit(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.spec = dict(goal="累计窗口", headers=["include/a.hpp"],sources=["src/b.cpp"],
                         test="tests/t.cpp",regression="tests/old.cpp")
        for name in ("include/a.hpp","src/b.cpp","tests/old.cpp"):
            (self.root/name).parent.mkdir(exist_ok=True)
            (self.root/name).write_bytes(b"//original")
        self.job = controller.prepare(self.spec,"plan",self.root)

    def test_cost_routing(self):
        self.assertEqual(controller.route(self.spec),"TEAM")
        small=dict(self.spec,sources=[])
        self.assertEqual(controller.route(small),"DIRECT")
        self.assertEqual(controller.route(dict(small,independent=True)),"TEAM")
        pair=dict(self.spec,sources=["src/a.cpp"])
        del pair["regression"]
        self.assertEqual(controller.route(pair),"DIRECT")
        spec=self.root/"brief.json"
        spec.write_text(json.dumps(small))
        with patch.object(controller.subprocess,"Popen") as launch:
            self.assertEqual(controller.main([str(spec)]),0)
            launch.assert_not_called()

    def test_scope(self):
        with self.assertRaises(ValueError):
            controller.route(dict(self.spec,managed=True))
        for value in ["tests/../a.cpp","tests/x;id.cpp","tests/old.cpp"]:
            with self.assertRaises(ValueError):
                controller.prepare(dict(self.spec,test=value),"plan",self.root)
        self.assertNotIn("tests/old.cpp",self.job["tasks"])
        self.assertEqual(self.job["workers"],["doubao-dsflash"])
        self.assertIn("tests/old.cpp",self.job["check"][-1])
        self.assertNotIn("tests/old.cpp",self.job["worker_acceptance"]["check"][-1])

    def test_curated_matching(self):
        self.assertFalse(lessons("format string"))
        self.assertIn("meter",lessons("counter"))
        self.assertIn("layout",lessons("张量维度"))
        self.assertNotIn("irrelevant",str(lessons("irrelevant state transition")))

    def test_receipt_compact_and_verified(self):
        folder=self.root
        data={name:"x" for name in self.job["tasks"]}
        for name in data:
            p=folder/"candidate"/name
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_bytes(b"x")
        matrix=dict(total=51,status="PASS",failed=0,exit_code=0)
        proof=dict(matrix=matrix,sha256=digest(data),reviewed=True,check=dict(exit_code=0))
        (folder/"request.json").write_text(json.dumps(dict(job=self.job)))
        (folder/"module-evidence.json").write_text(json.dumps(proof))
        (folder/"production.patch").write_text("z"*8000)
        status=dict(status="CHECK_EXIT_ZERO",unwanted="oversized"*2000)
        item=controller.receipt(folder,status)
        self.assertLess(len(json.dumps(item)),400)
        self.assertEqual(item["matrix"],51)
        p.write_text("changed")
        with self.assertRaises(ValueError):
            controller.receipt(folder,status)

    def test_launcher_exits_before_controller(self):
        # Isolate only the inner run() with a delayed local stand-in. No CLI quota.
        package=self.root/"agenthub_orchestration"
        package.mkdir()
        (package/"__init__.py").touch()
        shutil.copyfile(controller.__file__,package/"lean_submit.py")
        for name in ("lean_economy.py","lean_verify.py","lean_check.py"):
            shutil.copyfile(Path(controller.__file__).with_name(name),package/name)
        storage=self.root/"agenthub_workers"
        storage.mkdir()
        (storage/"__init__.py").touch()
        (storage/"storage.py").write_text(
            "import json\npath_lock=None\ndef read_json(p, default=None): return json.loads(p.read_bytes()) if p.exists() else default\n"
            "def atomic_write_json(p,d): p.write_text(json.dumps(d))\n")
        (package/"lean.py").write_text(
            "import os,time\ndef run(folder):\n"
            " assert os.environ.get('PYTHONPATH')=='project src'\n"
            " for i in range(200):\n"
            "  if (folder/'release').exists(): return dict(status='BLOCKED',reason='stand-in finished')\n"
            "  time.sleep(.05)\n")
        (self.root/"brief.json").write_text(json.dumps(self.spec))
        result=subprocess.run([sys.executable,"-I","-c",
            "import sys; sys.path.insert(0,sys.argv[1]);"
            "from agenthub_orchestration.lean_submit import main;"
            "main(['brief.json','--strategy','plan'])",str(self.root)],cwd=self.root,timeout=10,
            capture_output=True,check=True,env=dict(os.environ,HOME=str(self.root),
            USERPROFILE=str(self.root),PYTHONPATH="project src"))
        folder=self.root/".agenthub-lean"/json.loads(result.stdout)["run"]
        self.assertFalse((folder/"delivery.json").exists())
        (folder/"release").touch()
        for _ in range(150):
            if (folder/"delivery.json").exists():
                break
            time.sleep(.05)
        time.sleep(.2)
        self.assertEqual(json.loads((folder/"delivery.json").read_bytes())["reason"],"stand-in finished")

    def test_project_check_does_not_import_hub_instead_of_target(self):
        project = self.root/"project src"
        package = project/"agenthub_orchestration"
        package.mkdir(parents=True)
        (package/"__init__.py").touch()
        (package/"lean_check.py").write_text("target = 123\n")
        launcher = Path(controller.__file__).resolve().parents[2]/"scripts"/"lean_entry.py"
        result = subprocess.run([sys.executable,"-I","-X","utf8",str(launcher),
            "check",sys.executable,"-B","-c",
            "from agenthub_orchestration.lean_check import target; print(target)"],
            capture_output=True,cwd=self.root,timeout=15,
            env=dict(os.environ,HOME=str(self.root),USERPROFILE=str(self.root),PYTHONPATH=str(project)))
        self.assertEqual(result.returncode,0,result.stderr[-400:])
        row=json.loads(result.stdout)
        self.assertEqual(Path(row["log"]).read_bytes().strip(),b"123")

    def test_cpp_worker_gets_full_public_check_chain(self):
        command=self.job["check"][-1]
        self.assertIn(command,self.job["leader_plan"]["acceptance"])
        self.assertNotIn("acceptance.cpp",self.job["leader_plan"]["acceptance"])
        self.assertIn("tests/old.cpp",command)
        self.assertIn("-fsanitize=undefined",command)

    def test_wait_records_interrupted_controller_without_redispatch(self):
        from agenthub_orchestration import lean_native
        folder = self.root/"run-interrupted"
        folder.mkdir()
        (self.root/"src/foo.py").write_text("foo = 1")
        (self.root/"tests/old.py").write_text("import foo")
        job = controller.prepare(dict(goal="fix foo", sources=["src/foo.py"],
            regression="tests/old.py", test="tests/new.py"), "plan", self.root)
        (folder/"request.json").write_text(json.dumps(dict(job=job,limit=2,agy=None)))
        # Die after the durable launch debit, before native CLI completion.
        code = subprocess.call([sys.executable, "-c",
            "import os, pathlib; from agenthub_orchestration import lean, lean_native; "
            "lean_native.launch=lambda *a: os._exit(23); lean.run(pathlib.Path.cwd())"],
            env=dict(os.environ,PYTHONPATH=str(Path(controller.__file__).resolve().parents[1])),
            cwd=folder,timeout=15)
        self.assertEqual(code,23)
        self.assertFalse((folder/"delivery.json").exists())
        old = (folder/"budget.json").read_bytes()
        with patch.object(lean_native,"launch",side_effect=AssertionError("duplicate")):
            result = controller.wait_receipt(folder,code)
            resumed = controller.finalize(folder)
        self.assertIn("checkpoint",resumed["reason"])
        for row in (result,resumed):
            self.assertEqual((row["status"],row["category"],row["attempts"],row["controller_exit"]),
                             ("BLOCKED","uncertain",1,23))
            self.assertNotIn("ticket",json.dumps(row))
        self.assertEqual(old,(folder/"budget.json").read_bytes())

    def test_wait_missing_delivery_is_not_success_even_on_clean_exit(self):
        result = controller.wait_receipt(self.root,0)
        self.assertEqual(result["status"],"BLOCKED")
        self.assertEqual(result["controller_exit"],0)
        self.assertEqual(result["attempts"],0)
        self.assertNotIn("review_id",result)

    def test_wait_preserves_normal_delivery(self):
        delivery = dict(status="BLOCKED",reason="ordinary refusal")
        (self.root/"delivery.json").write_text(json.dumps(delivery))
        self.assertEqual(controller.wait_receipt(self.root,2),delivery)
        self.assertFalse((self.root/"controller-exit.json").exists())

    def incomplete_team(self,limit):
        from agenthub_orchestration import lean_native,lean
        folder=self.root/"run-recover"
        folder.mkdir()
        (self.root/"tests/old.cpp").write_text('#include "a.hpp"\nint main(){return inc(0)!=1;}')
        job=controller.prepare(self.spec,"add one within 0..49",self.root)
        calls=[]
        def launch(work,model,prompt,timeout):
            calls.append(prompt)
            if len(calls)==1:
                (work/"acceptance.cpp").write_text(
                    '#include "a.hpp"\n#include <cstdio>\nint main(){for(int i=0;i<50;i++){'
                    'if(inc(i)!=i+1)return 1;printf("AH_CASE normal.%d PASS\\n",i);}return 0;}')
            elif len(calls)==2:
                (work/"include/a.hpp").write_text("int inc(int);\n")
                (work/"src/b.cpp").write_text("int inc(int n){return n+1;}\n")
            elif len(calls)==3:
                self.assertIn("缺少",prompt)
                self.assertIn("n+1",(work/"src/b.cpp").read_text())
                self.assertFalse((work/"acceptance.cpp").exists())
                self.assertNotIn("normal.%d",prompt)
                (work/"tests/t.cpp").write_text('#include "a.hpp"\nint main(){return inc(48)!=49;}')
            else:
                self.assertTrue((work/"acceptance.cpp").is_file())
                return "PASS",{}
            return "done",{}
        with patch.object(lean_native,"launch",side_effect=launch):
            row=lean.run(folder,job,limit=limit)
            resumed=lean.run(folder)
            self.assertEqual(resumed["status"],row["status"])
            if row["status"]!="BLOCKED":
                self.assertEqual(resumed,row)
        return folder,row,len(calls)

    def test_missing_team_test_preserves_review_slot(self):
        folder,row,calls=self.incomplete_team(3)
        self.assertEqual((row["status"],calls),("BLOCKED",2))
        self.assertFalse((folder/"module-evidence.json").exists())

    @unittest.skipUnless(os.name=="nt" and shutil.which("wsl.exe"),"Windows WSL required")
    def test_missing_team_test_real_cpp_chain(self):
        folder,row,calls=self.incomplete_team(4)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        item=controller.receipt(folder,row)
        self.assertEqual((item["matrix"],item["repairs"],calls),(50,1,4))
        self.assertTrue(item["reviewed"] and item["patches_verified"])
