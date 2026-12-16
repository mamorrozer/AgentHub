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
        shutil.copyfile(Path(controller.__file__).with_name("lean_economy.py"),package/"lean_economy.py")
        storage=self.root/"agenthub_workers"
        storage.mkdir()
        (storage/"__init__.py").touch()
        (storage/"storage.py").write_text(
            "import json\npath_lock=None\ndef read_json(p, default=None): return json.loads(p.read_bytes()) if p.exists() else default\n"
            "def atomic_write_json(p,d): p.write_text(json.dumps(d))\n")
        (package/"lean.py").write_text(
            "import time\ndef run(folder):\n"
            " for i in range(200):\n"
            "  if (folder/'release').exists(): return dict(status='BLOCKED',reason='stand-in finished')\n"
            "  time.sleep(.05)\n")
        (self.root/"brief.json").write_text(json.dumps(self.spec))
        result=subprocess.run([sys.executable,"-P","-c",
            "from agenthub_orchestration.lean_submit import main;"
            "main(['brief.json','--strategy','plan'])"],cwd=self.root,timeout=10,
            capture_output=True,check=True,env=dict(os.environ,HOME=str(self.root),
            USERPROFILE=str(self.root),PYTHONPATH=str(self.root)))
        folder=self.root/".agenthub-lean"/json.loads(result.stdout)["run"]
        self.assertFalse((folder/"delivery.json").exists())
        (folder/"release").touch()
        for _ in range(150):
            if (folder/"delivery.json").exists():
                break
            time.sleep(.05)
        time.sleep(.2)
        self.assertEqual(json.loads((folder/"delivery.json").read_bytes())["reason"],"stand-in finished")
