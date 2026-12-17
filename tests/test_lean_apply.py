"""A real native controller fixture with a fake editor. No provider calls."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_apply as apply, lean_native, lean_submit as submit
from agenthub_orchestration.lean import run

OLD = """import unittest
from lib import f
class Test(unittest.TestCase):
    def test_old(self):
        self.assertEqual(f(12),12)
"""
NEW = OLD.replace("test_old","test_new").replace("f(12)","f(-12)")
EDIT = b"def f(x): return abs(x)\r\n"
GOOD = [sys.executable,"-c","print('Ran 2 tests in 0.1s\\nOK')"]


class Apply(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root/"run-example"
        self.folder.mkdir()
        self.project = self.root/"project"
        self.src = self.project/"src/lib.py"
        self.old = self.project/"tests/old.py"
        self.new = self.project/"tests/new.py"
        for path in (self.src,self.old):
            path.parent.mkdir(parents=True)
        self.base = b"def f(x): return x\r\n"
        self.src.write_bytes(self.base)
        self.old.write_bytes(OLD.encode())
        spec = dict(goal="absolute value", sources=["src/lib.py"], regression="tests/old.py", test="tests/new.py")
        job = submit.prepare(spec,"keep API",self.project)

        def edit(work,*args):
            (work/"tests/new.py").write_bytes(NEW.encode())
            (work/"src/lib.py").write_bytes(EDIT)
            return "ok",{}

        with patch.object(lean_native,"launch",side_effect=edit):
            summary = run(self.folder,job,limit=1)
        self.assertEqual(summary["status"],"CHECK_EXIT_ZERO",summary)
        item = submit.receipt(self.folder,summary)
        self.key = item["review_id"]
        (self.folder/"delivery.json").write_text(json.dumps(item))

    def handoff(self, cmd=GOOD, **kwargs):
        return apply.handoff(self.folder,self.project,self.key,cmd,**kwargs)

    def test_failed_check_survives_successful_retry(self):
        failure=self.handoff([sys.executable,"-c","raise SystemExit(1)"])
        self.assertEqual(failure["status"],"ROLLED_BACK")
        self.assertEqual(self.handoff()["status"],"APPLIED")
        saved,=self.folder.glob("prior-apply-*.json")
        self.assertEqual(json.loads(saved.read_bytes()),failure)

    def test_preview_checkout_retest_and_repeat(self):
        preview = apply.handoff(self.folder,self.project)
        self.assertEqual(preview["status"],"PREVIEW")
        self.assertFalse(self.new.exists())
        self.assertEqual(self.src.read_bytes(),self.base)
        with self.assertRaises(ValueError):
            apply.handoff(self.folder,self.project,"old",GOOD)
        with self.assertRaises(ValueError):
            self.handoff([])
        command = [sys.executable,"-I","-B","-c",submit._UNITTEST,"old.py","new.py"]
        row = self.handoff(command)
        self.assertEqual(row["status"],"APPLIED",row)
        self.assertEqual(row["check"]["tests"],2)
        self.assertEqual(self.src.read_bytes(),EDIT)
        self.assertEqual(self.new.read_bytes(),NEW.encode())
        with patch.object(apply,"_run",side_effect=AssertionError):
            self.assertEqual(self.handoff(command)["status"],"ALREADY_APPLIED")
            with self.assertRaisesRegex(ValueError,"different check"):
                self.handoff(GOOD)

    def test_no_clobber_on_drift_or_test_collision(self):
        for path in (self.src,self.old,self.new):
            original = apply._read(path)
            path.write_bytes(b"other")
            with self.assertRaisesRegex(ValueError,"frozen inputs"):
                self.handoff()
            self.assertEqual(path.read_bytes(),b"other")
            path.unlink() if original is None else path.write_bytes(original)
            self.assertEqual(self.src.read_bytes(),self.base)

    def test_verify_again_on_use(self):
        for path in ("candidate/src/lib.py","production.patch","review.patch"):
            f = self.folder/path
            original = f.read_bytes()
            f.write_bytes(original+b"x")
            with self.assertRaises(ValueError):
                self.handoff()
            f.write_bytes(original)
        (self.folder/"delivery.json").write_text('{"status":"BLOCKED"}')
        with self.assertRaises(ValueError):
            self.handoff()
        self.assertEqual(self.src.read_bytes(),self.base)
        self.assertFalse(self.new.exists())

    def test_rollback_nonzero_empty_skipped_unknown_timeout_and_masked_failure(self):
        for script in ("raise SystemExit(1)", "print('No tests were found!!!')",
                       "print('Ran 1 test in 0.1s\\nOK (skipped=1)')","print('built')",
                       "print('50% tests passed, 1 tests failed out of 2')","import time; time.sleep(8)"):
            with self.subTest(script=script):
                row = self.handoff([sys.executable,"-c",script], timeout=1)
                self.assertEqual(row["status"],"ROLLED_BACK",row)
                if "sleep" in script:
                    self.assertEqual(row["check"]["status"],"TIMEOUT")
                self.assertFalse(self.new.exists())
                self.assertEqual(self.src.read_bytes(),self.base)

    def test_preserve_external_change(self):
        cmd = [sys.executable,"-c","from pathlib import Path; Path('src/lib.py').write_bytes(b'my edit'); print('Ran 1 test in 0.1s\\nOK')"]
        result = self.handoff(cmd)
        self.assertEqual(result["status"],"CONFLICT")
        self.assertEqual(result["conflicts"],["src/lib.py"])
        self.assertEqual(self.src.read_bytes(),b"my edit")
        self.assertFalse(self.new.exists())

    def test_crash_then_resume(self):
        with patch.object(apply,"_verify",side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.handoff()
        self.assertEqual(apply.handoff(self.folder,self.project)["status"],"PENDING")
        with self.assertRaisesRegex(ValueError,"different command"):
            self.handoff([sys.executable,"-c","pass"])
        self.assertEqual(self.handoff()["status"],"APPLIED")

    def test_partial_write_failure(self):
        real = apply._write
        def fail_second(path,expected,value):
            if path == self.new:
                raise OSError("disk full")
            real(path,expected,value)
        with patch.object(apply,"_write",side_effect=fail_second):
            self.assertEqual(self.handoff()["status"],"ROLLED_BACK")
        self.assertEqual(self.src.read_bytes(),self.base)

    def test_ctest_skips_cannot_validate_a_handoff(self):
        script = "print('Test #1: alpha ....***Skipped\\n100% tests passed, 0 tests failed out of 1')"
        row = self.handoff([sys.executable,"-c",script])
        self.assertEqual(row["status"],"ROLLED_BACK")
        self.assertEqual(row["check"]["status"],"UNVERIFIED")

    def test_medium_verified_review_is_self_contained(self):
        patch_text = "+constexpr int scale = 1000000000;\n"*70
        self.assertTrue(submit._inline_review(dict(patches_verified=True),patch_text))
        self.assertFalse(submit._inline_review({},patch_text))
        self.assertFalse(submit._inline_review(dict(patches_verified=True),patch_text*2))

    def test_invalid_paths(self):
        for name in ("../README.md", ".git/config","/absolute","C:/absolute","tests/../src/lib.py"):
            with self.assertRaises(ValueError):
                apply._path(self.project,name)
