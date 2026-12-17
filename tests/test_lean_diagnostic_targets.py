"""Repair only the output identified by a diagnostic, never a basename sibling."""
import json
import unittest

from agenthub_orchestration.lean_verify import _diagnose


class DiagnosticTargets(unittest.TestCase):
    def diagnose(self, text):
        row = _diagnose({"status": "FAILED", "diagnostics": [text]}, text,
                        {"private/a.c"}, ["a.c", "src/a.c", "b.c"])
        self.assertNotIn("private", json.dumps(row))
        return row

    def test_relative_path_not_basename_or_reference_in_message(self):
        row = self.diagnose("./src/a.c:42:2: error: expected value, see b.c:7")
        self.assertEqual(row["targets"], ["src/a.c"])
        self.assertEqual(row["diagnostics"][1:], ["src/a.c:42"])

    def test_windows_msvc_and_python_paths(self):
        for text in (r"C:\temp dir\src\a.c(18,4): error C1234: private",
                     'File "/tmp/work/src/a.c", line 18, in f\nAssertionError: private'):
            with self.subTest(text=text):
                row = self.diagnose(text)
                self.assertEqual(row["targets"], ["src/a.c"])
                self.assertEqual(row["diagnostics"][1:], ["src/a.c:18"])

    def test_unrelated_paths_never_match_relative_basename(self):
        for path in ("private/a.c", "/tmp/job/private/a.c", "other/a.c", "other/src/a.c"):
            with self.subTest(path=path):
                self.assertEqual(self.diagnose(path + ":9: error: private")["targets"], [])

    def test_first_line_per_target_preserves_task_order(self):
        row = self.diagnose("src/a.c:3: error: private\nsrc/a.c:8: error: private\n"
                            "a.c:11: error: private\nb.c:1: note: private")
        self.assertEqual(row["targets"], ["a.c", "src/a.c"])
        self.assertEqual(row["diagnostics"][1:], ["a.c:11", "src/a.c:3"])

    def test_live_check_excludes_unlisted_sources_inside_and_outside_copy(self):
        import sys
        import tempfile
        from pathlib import Path
        from agenthub_orchestration.lean_verify import verify

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            work = folder / "work"
            work.mkdir()
            code = ("from pathlib import Path as P;"
                    "print(str(P.cwd()/'vendor/a.c')+':1: error: private');"
                    "print(str(P.cwd().parent/'src/a.c')+':2: error: private');"
                    "print(str(P.cwd()/'src/a.c')+':3: error: private');exit(1)")
            row = verify(folder, work, 0, [sys.executable, "-c", code], 10,
                         {"private/a.c"}, ["a.c", "src/a.c"])
            self.assertEqual(row["targets"], ["src/a.c"])
            self.assertEqual(row["diagnostics"], ["COMPILE_ERROR", "src/a.c:3"])

    def test_wsl_live_path_maps_only_the_current_copy(self):
        text = "/mnt/c/temp/job/src/a.c:5: error: private\n/mnt/c/temp/old/a.c:1: error: private"
        row = _diagnose({"status": "FAILED"}, text, {"private/a.c"}, ["a.c", "src/a.c"],
                        root=r"C:\temp\job")
        self.assertEqual(row["targets"], ["src/a.c"])
        self.assertEqual(row["diagnostics"], ["COMPILE_ERROR", "src/a.c:5"])
