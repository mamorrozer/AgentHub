#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Tests for scripts/portability_scan.py (v0.4.1 release-hygiene contract).

The scanner is a build gate as well as a report tool, so these tests cover
both halves: a machine path must block, and only an explicit, reasoned
acknowledgement may clear it.  Fixture paths are assembled at runtime so this
file never carries a developer path of its own.
"""
from __future__ import annotations

import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEP = chr(92)
FAKE_DEV = "D:" + SEP + "Agent" + "Hub" + SEP + "lab" + SEP + "product"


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

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, name: str, text: str) -> None:
        target = self.tmp / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def test_runtime_hardcode_blocks(self):
        self._write("app.py", 'TOOL = r"%s"\n' % FAKE_DEV)
        report = self.scanner.scan_tree(self.tmp)
        self.assertGreaterEqual(report["blocking_total"], 1)
        self.assertGreaterEqual(report["by_scope"].get("runtime", 0), 1)
        self.assertEqual(
            self.scanner.main(["--root", str(self.tmp), "--json", str(self.tmp / "r.json")]), 1)

    def test_runtime_scope_is_relative_to_scan_root(self):
        root = self.tmp / "evidence" / "candidate"
        self._write("evidence/candidate/app.py", 'TOOL = r"%s"\n' % FAKE_DEV)
        report = self.scanner.scan_tree(root)
        self.assertGreaterEqual(report["by_scope"].get("runtime", 0), 1)

    def test_docs_hardcode_blocks_as_well(self):
        # v0.4.1 tightened the old "docs are informational" rule: prose that
        # advertises a build-machine path is a packaging defect too.
        self._write("docs/NOTES.md", "历史证据在 %s\n" % FAKE_DEV)
        report = self.scanner.scan_tree(self.tmp)
        self.assertGreaterEqual(report["blocking_total"], 1)
        self.assertGreaterEqual(report["by_scope"].get("docs", 0), 1)

    def test_acknowledged_marker_clears_block(self):
        self._write("app.py", 'FALLBACK = r"%s"  # portability:ignore: reviewed example\n' % FAKE_DEV)
        report = self.scanner.scan_tree(self.tmp)
        self.assertEqual(report["blocking_total"], 0)
        self.assertEqual(report["acknowledged_total"], 1)

    def test_marker_without_reason_still_blocks(self):
        self._write("app.py", 'FALLBACK = r"%s"  # portability:ignore\n' % FAKE_DEV)
        report = self.scanner.scan_tree(self.tmp)
        self.assertEqual(report["blocking_total"], 1)
        self.assertEqual(report["acknowledged_total"], 0)

    def test_denied_file_is_reported_but_not_blocking_in_tree_mode(self):
        self._write("docs/INTERNAL_REPORT.md", "root: %s\n" % FAKE_DEV)
        self._write("app.py", "print('ok')\n")
        report = self.scanner.scan_tree(
            self.tmp, deny_paths=["docs/INTERNAL_REPORT.md"])
        self.assertEqual(report["excluded_total"], 1)
        self.assertEqual(report["blocking_total"], 0)
        # ... and the same hit blocks once the tree is staged as a package.
        packaged = self.scanner.scan_tree(
            self.tmp, mode="package", deny_paths=["docs/INTERNAL_REPORT.md"])
        self.assertGreaterEqual(packaged["blocking_total"], 1)

    def test_regex_escapes_are_not_paths(self):
        self._write("app.py", 'PATTERN = r"[0-9]\\\\d\\\\d"\n')
        report = self.scanner.scan_tree(self.tmp)
        self.assertEqual(report["blocking_total"], 0)

    def test_binary_artifacts_block_in_package_mode(self):
        (self.tmp / ".venv" / "bin").mkdir(parents=True)
        (self.tmp / ".venv" / "bin" / "probe.exe").write_bytes(b"MZ")
        # Without a policy the scanner is strict; the release policy excludes
        # a local .venv, so a tree scan stays quiet and the package scan does not.
        excluded = lambda rel: rel.startswith(".venv")
        tree = self.scanner.scan_tree(self.tmp, exclude_fn=excluded)
        self.assertEqual(tree["blocking_total"], 0)
        self.assertGreaterEqual(self.scanner.scan_tree(self.tmp)["blocking_total"], 1)
        self.assertGreaterEqual(
            self.scanner.scan_tree(self.tmp, mode="package", exclude_fn=excluded)["blocking_total"], 1)


if __name__ == "__main__":
    unittest.main()
