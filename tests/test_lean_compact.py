"""Bounded CLI summaries and exact local log recovery."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration.lean_check import compact, main


class CompactCommandTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=self.root))

    def run_cli(self, *args):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            self.assertEqual(main(list(args)), 0)
        return json.loads(stream.getvalue())

    def test_all_short_lines(self):
        text = "first\n second\nthird\nfourth\nfourth\n"
        self.assertEqual(compact(text, 0)["diagnostics"], text.splitlines())

    def test_dedup_with_middle_error(self):
        text = "start\n" + "info\n" * 4000 + "source.c:4: error: missing x\n" + "info\n" * 1000 + "end\n"
        row = compact(text, 3)
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual(row["diagnostics"], ["start", "info", "source.c:4: error: missing x", "end"])
        self.assertLess(row["summary_chars"], 400)

    def test_recover_log(self):
        row = self.run_cli("--",sys.executable,"-c","for i in range(2000): print(i)")
        log = Path(row["log"])
        self.assertEqual(row["sha256"], hashlib.sha256(log.read_bytes()).hexdigest())
        for low in (1, 815, 1998):
            item = self.run_cli("--read",str(log),str(low),"3")
            self.assertEqual(item["lines"], [str(i) for i in range(low - 1,low + 2)])
            self.assertFalse(item["truncated"])
        self.assertEqual(self.run_cli("--read",str(log),"2001","1")["lines"], [])

    def test_bound_and_next(self):
        row = self.run_cli("--",sys.executable,"-c","print('a'*100000); print('tail')")
        item = self.run_cli("--read",row["log"],"1","2")
        self.assertTrue(item["truncated"])
        self.assertEqual(item["lines"], ["a"*4096])
        self.assertEqual(self.run_cli("--read",row["log"],"2","1")["lines"], ["tail"])

    def test_reject_outside_or_changed(self):
        row = self.run_cli("--",sys.executable,"-c","print(1)")
        log = Path(row["log"])
        other = self.root / log.name
        other.write_bytes(log.read_bytes())
        other.with_suffix(".sha256").write_text(row["sha256"])
        log.write_bytes(b"changed")
        for args in ((other,1,1),(log,1,1),(log,0,1),(log,1,101),(log,1,-2)):
            with self.assertRaises(SystemExit):
                self.run_cli("--read", *map(str,args))
