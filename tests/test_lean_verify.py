import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration.lean_verify import verify


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.work = self.folder / "candidate"
        self.work.mkdir()

    def check(self, argv, round_id=0, timeout=3):
        return verify(self.folder, self.work, round_id, argv, timeout,
                      {"private.py"}, ["a.c", "b.c"])

    def test_timeout_process_tree_no_replay(self):
        code = ("import subprocess, sys, time;"
                "child = subprocess.Popen([sys.executable,'-c','import time; time.sleep(5)']);"
                "print(child.pid,flush=True); time.sleep(5)")
        info = self.check([sys.executable, "-c", code], timeout=0.6)
        self.assertEqual(info["status"], "TIMEOUT")
        self.assertEqual(info["exit_code"], 124)
        if os.name == "nt":
            import ctypes
            pid = int((self.folder/"check-0.txt").read_text().strip())
            kernel = ctypes.windll.kernel32
            kernel.OpenProcess.restype = ctypes.c_void_p
            handle = kernel.OpenProcess(0x00100000, False, pid)
            if handle:
                try:
                    self.assertEqual(kernel.WaitForSingleObject(ctypes.c_void_p(handle), 500), 0)
                finally:
                    kernel.CloseHandle(ctypes.c_void_p(handle))
        self.assertEqual(json.loads((self.folder/"verify-0.json").read_text())["state"], "done")
        with patch("subprocess.Popen",side_effect=AssertionError("replay")):
            self.assertEqual(self.check([]), info)
        self.assertEqual(self.check([sys.executable,"-c","pass"],1)["status"], "EXIT_ZERO")

    def test_missing(self):
        info = self.check([str(self.folder/"not-present-34346.exe")])
        self.assertEqual(info["status"], "START_FAILED")
        self.assertEqual(info["exit_code"], 127)
        self.assertEqual(self.check([]),info)

    def test_diagnostics(self):
        code = "print('b.c:20:4: error: conflicting types for PRIVATE_SENTINEL from private.py');exit(1)"
        info = self.check([sys.executable, "-c", code])
        self.assertEqual(info["targets"], ["b.c"])
        self.assertEqual(info["diagnostics"], ["INTERFACE_MISMATCH","b.c:20"])
        self.assertNotIn("PRIVATE_SENTINEL",json.dumps(info))
        self.assertNotIn("private.py",json.dumps(info))
        self.assertIn("PRIVATE_SENTINEL",(self.folder/"check-0.txt").read_text())

    def test_legacy_started(self):
        (self.folder/"verify-0.json").write_text('{"state":"started"}')
        with self.assertRaisesRegex(RuntimeError,"uncertain check"):
            self.check([])

    def test_legacy_done(self):
        result = dict(state="done",info=dict(status="FAILED",diagnostics=["secret"]))
        (self.folder/"verify-0.json").write_text(json.dumps(result))
        (self.folder/"check-0.txt").write_text('File "a.c", line 11\nAssertionError: secret')
        info = self.check([])
        self.assertEqual(info["diagnostics"],["ASSERTION_FAILED","a.c:11"])
        self.assertNotIn("secret",json.dumps(info))

    def test_reject_bad_timeout(self):
        with self.assertRaises(ValueError):
            self.check([],timeout=-1)
        self.assertFalse((self.folder/"verify-0.json").exists())

    def test_preflight_preserves_local_programs_and_never_executes(self):
        from agenthub_orchestration.lean_verify import preflight
        with patch("subprocess.Popen",side_effect=AssertionError("unexpected launch")):
            preflight(dict(check=["./tool"]),[])
            preflight(dict(check=["helper"],inputs={"helper":"x"}),[])
            preflight(dict(check=["build"]),["build"])
            preflight(dict(check=[sys.executable,"-c","raise RuntimeError"]),[])
            with self.assertRaisesRegex(RuntimeError,"primary check command unavailable"):
                preflight(dict(check=["agenthub-absent-check-7094"]),[])
