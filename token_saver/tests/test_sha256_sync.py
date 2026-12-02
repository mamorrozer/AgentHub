# -*- coding: utf-8 -*-
"""Tests for the authoritative/deployment SHA-256 sync tool (never deletes)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
TOKEN_SAVER_DIR = TESTS_DIR.parent
if str(TOKEN_SAVER_DIR) not in sys.path:
    sys.path.insert(0, str(TOKEN_SAVER_DIR))

import sha256_sync  # noqa: E402


class Sha256SyncTests(unittest.TestCase):
    def test_manifest_and_compare_detect_changes_missing_and_extra(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            deploy = Path(tmp) / "deploy"
            source.mkdir()
            deploy.mkdir()
            (source / "a.py").write_text("print('a')\n", encoding="utf-8")
            (source / "b.md").write_text("# b\n", encoding="utf-8")
            (deploy / "a.py").write_text("print('changed')\n", encoding="utf-8")
            (deploy / "extra.txt").write_text("keep me\n", encoding="utf-8")

            manifest = sha256_sync.build_manifest(source)
            self.assertEqual(manifest["file_count"], 2)
            self.assertEqual(set(manifest["files"]), {"a.py", "b.md"})

            cmp = sha256_sync.compare(source, deploy)
            self.assertEqual(cmp["changed"], ["a.py"])
            self.assertEqual(cmp["missing_in_deployment"], ["b.md"])
            self.assertEqual(cmp["extra_in_deployment"], ["extra.txt"])
            self.assertFalse(cmp["in_sync"])
            self.assertEqual(cmp["extra_policy"], "PRESERVE_NOT_DELETE")

    def test_sync_apply_copies_without_deleting_extras(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            deploy = Path(tmp) / "deploy"
            source.mkdir()
            deploy.mkdir()
            (source / "a.py").write_text("print('a')\n", encoding="utf-8")
            (source / "b.md").write_text("# b\n", encoding="utf-8")
            (deploy / "a.py").write_text("print('changed')\n", encoding="utf-8")
            (deploy / "extra.txt").write_text("keep me\n", encoding="utf-8")

            report = sha256_sync.sync(source, deploy, apply=True)
            self.assertEqual(report["copied"], ["b.md", "a.py"])
            self.assertEqual(report["failed"], [])
            self.assertEqual((deploy / "a.py").read_text(encoding="utf-8"), "print('a')\n")
            self.assertTrue((deploy / "extra.txt").is_file())
            self.assertEqual(report["extra_in_deployment"], ["extra.txt"])
            self.assertTrue(report["after"]["in_sync"])
            self.assertEqual(report["after"]["extra_in_deployment"], ["extra.txt"])

    def test_sync_verify_only_does_not_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            deploy = Path(tmp) / "deploy"
            source.mkdir()
            deploy.mkdir()
            (source / "a.py").write_text("print('a')\n", encoding="utf-8")
            (deploy / "a.py").write_text("print('old')\n", encoding="utf-8")

            report = sha256_sync.sync(source, deploy, apply=False)
            self.assertEqual(report["copied"], [])
            self.assertEqual((deploy / "a.py").read_text(encoding="utf-8"), "print('old')\n")
            self.assertFalse(report["after"]["in_sync"])

    def test_manifest_json_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            source.mkdir()
            (source / "a.py").write_text("print('a')\n", encoding="utf-8")
            out = Path(tmp) / "manifest.json"
            sha256_sync.write_json(sha256_sync.build_manifest(source), out)
            doc = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(doc["schema"], sha256_sync.SCHEMA)
            self.assertEqual(doc["files"]["a.py"]["size"], (source / "a.py").stat().st_size)


if __name__ == "__main__":
    unittest.main()
