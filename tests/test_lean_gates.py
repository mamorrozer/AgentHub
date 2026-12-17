import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_native, lean_submit
from agenthub_orchestration.lean import run


class Gates(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder=self.root/"run-gates"
        self.folder.mkdir()
        self.calls=[]
        self.job=dict(goal="correct the module",harness="native",mode="SINGLE",
                      workers=["doubao-dsflash"],baseline_test="old.py",
                      leader_plan=dict(strategy="change",risks="compatibility",acceptance="old"),
                      inputs={"old.py":"pass","lib.py":"old"},tasks={"lib.py":"edit"},
                      max_repairs=1,check=[sys.executable,"old.py"])
        (self.root/"private.py").write_text(
            "from pathlib import Path\n"
            "if Path('lib.py').read_text()!='fixed':\n"
            " print('private detail');exit(22)\n"
            "print('actual passed')\n")
        self.check=dict(name="wire",argv=[sys.executable,"private.py"],success="actual passed",
                        repair_exit=22,hint="verify ordering")

    def bind(self,*checks,files=None):
        path=self.root/"gates.json"
        path.write_text(json.dumps(dict(files=["private.py"] if files is None else files,checks=checks)))
        lean_submit.bind_gates(self.job,path,self.root)

    def execute(self):
        def edit(work,model,prompt,timeout):
            self.calls.append(prompt)
            self.assertNotIn("private",prompt)
            self.assertFalse((work/"private.py").exists())
            (work/"lib.py").write_text("fixed" if len(self.calls)>1 else "bug")
            return "ok",{}
        with patch.object(lean_native,"launch",edit):
            return run(self.folder,self.job,limit=2)

    def test_frozen_check_feedback_repairs_and_resume(self):
        self.bind(self.check,dict(name="proof",argv=[sys.executable,"-c","print('done')"],success="done"))
        (self.root/"private.py").write_text("raise RuntimeError()")
        result=self.execute()
        self.assertEqual(result["status"],"CHECK_EXIT_ZERO",result)
        self.assertEqual(result["repairs"],1)
        self.assertIn("verify ordering",self.calls[1])
        self.assertNotIn("verify ordering",self.calls[0])
        self.assertEqual(self.execute(),result)
        self.assertEqual(len(self.calls),2)
        self.assertFalse((self.folder/"candidate/private.py").exists())
        proof=json.loads((self.folder/"module-evidence.json").read_bytes())
        self.assertEqual(proof["project_checks"],["wire","proof"])
        rejected=json.loads((self.folder/"rejected-0.json").read_bytes())
        self.assertEqual(rejected["outputs"],{"lib.py":"bug"})
        self.assertEqual(rejected["sha256"],lean_native.digest(rejected["outputs"]))
        self.assertNotEqual(rejected["sha256"],proof["sha256"])
        self.assertNotIn("private",str(rejected))
        self.assertFalse((self.folder/"rejected-1.json").exists())

    def test_unmapped_environment_error_does_not_request_rewrite(self):
        self.bind(dict(self.check,argv=[sys.executable,"-c","exit(3)"]))
        result=self.execute()
        self.assertEqual(result["status"],"BLOCKED")
        self.assertEqual(len(self.calls),1)
        self.assertIn("exit 3",result["reason"])

    def test_exit_zero_without_evidence(self):
        self.bind(dict(self.check,argv=[sys.executable,"-c","print('no tests')"]))
        result=self.execute()
        self.assertEqual(result["status"],"BLOCKED")
        self.assertIn("missing success marker",result["reason"])
        self.assertEqual(len(self.calls),1)

    def test_no_aliases_no_overrides(self):
        for name in ("lib.py","OLD.py","../private.py","C:/tmp/a","./private.py"):
            with self.assertRaises(ValueError):
                self.bind(self.check,files=[name])
        with self.assertRaises(ValueError):
            self.bind(self.check,self.check)
        for change in (dict(name="../bad"),dict(argv="cmd"),dict(repair_exit=0),dict(success="")):
            with self.assertRaises(ValueError):
                self.bind(dict(self.check,**change))

    def test_same_round_reuse_bound_to_candidate_gate_private_inputs_and_log(self):
        self.bind(self.check)
        def verify(data="fixed"):
            return lean_native.project_checks(self.folder,self.job,self.job["inputs"],
                                              {"lib.py":data},0,["lib.py"])
        self.assertEqual(verify(),(["wire"],None))
        with patch("agenthub_orchestration.lean_verify._run",side_effect=AssertionError):
            self.assertEqual(verify(),(["wire"],None))
            with self.assertRaisesRegex(RuntimeError,"binding changed"):
                verify("different")
            with patch.dict(self.job["local_files"],{"private.py":"other"}):
                with self.assertRaisesRegex(RuntimeError,"binding changed"):
                    verify()
            with patch.dict(self.job["local_checks"][0],{"success":"other"}):
                with self.assertRaisesRegex(RuntimeError,"binding changed"):
                    verify()
            (self.folder/"check-project-0-wire.txt").write_text("changed")
            with self.assertRaisesRegex(RuntimeError,"binding changed"):
                verify()
