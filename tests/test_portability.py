#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""P03: portability scanner must flag runtime hardcodes and ignore docs/markers."""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_scanner():
    spec = importlib.util.spec_from_file_location(
        "portability_scan_under_test", ROOT / "scripts" / "portability_scan.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PortabilityScannerTests(unittest.TestCase):
    def setUp(self):
        self.scanner = _load_scanner()
        self.tmp = Path(tempfile.mkdtemp(prefix="ah_port_"))
        self._old_root = self.scanner.ROOT
        self.scanner.ROOT = self.tmp

    def tearDown(self):
        self.scanner.ROOT = self._old_root
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_runtime_hardcode_is_a_blocker(self):
        (self.tmp / "app.py").write_text(
            'TOOL = r"D:\\AgentHub\\tools\\agy\\bin\\agy.exe"\n', encoding="utf-8")
        report = self.scanner.scan()
        runtime = [f for f in report["findings"] if f.get("scope") == "runtime"]
        self.assertGreaterEqual(len(runtime), 1)
        self.assertGreaterEqual(report["runtime_findings"], 1)
        self.assertEqual(self.scanner.main([]), 1)

    def test_docs_paths_are_informational(self):
        (self.tmp / "NOTES.md").write_text(
            "历史证据在 D:\\AgentHub\\release\\AgentHub_V1.3_Personal\n", encoding="utf-8")
        report = self.scanner.scan()
        self.assertEqual(report["runtime_findings"], 0)
        self.assertGreaterEqual(report["findings_total"], 1)
        self.assertEqual(self.scanner.main([]), 0)

    def test_explicit_ignore_marker(self):
        # The fixture path is assembled at runtime so this shipped test does not
        # itself contain a developer path.
        sep = chr(92)
        fake = "D:" + sep + "AgentHub" + sep + "lab"
        (self.tmp / "app.py").write_text(
            'FALLBACK = r"' + fake.replace(sep, sep + sep) + '"  # portability:ignore reviewed\n',
            encoding="utf-8")
        report = self.scanner.scan()
        self.assertEqual(report["runtime_findings"], 0)

    def test_regex_escapes_are_not_paths(self):
        (self.tmp / "app.py").write_text('PATTERN = r"[0-9]\\d\\d"\n', encoding="utf-8")
        report = self.scanner.scan()
        self.assertEqual(report["runtime_findings"], 0)


if __name__ == "__main__":
    unittest.main()
