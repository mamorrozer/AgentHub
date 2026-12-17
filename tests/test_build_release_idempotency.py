# -*- coding: utf-8 -*-
"""Rebuilding from an already-materialized tree must remain safe and idempotent."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_release  # noqa: E402


class StageUserDocsTests(unittest.TestCase):
    def setUp(self):
        self.stage = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.stage / "docs").mkdir()
        for name in ("README.en.md", "START_HERE.md",
                     "THIRD_PARTY_NOTICES.md", "CHANGELOG.md"):
            (self.stage / "docs" / name).write_text(
                "# %s\n\ndocs source\n" % name, encoding="utf-8")

    def test_identical_materialized_root_documents_are_kept(self):
        build_release.stage_user_docs(self.stage)
        first = {p.name: p.read_bytes() for p in self.stage.glob("*.md")
                 if p.parent == self.stage}
        build_release.stage_user_docs(self.stage)
        second = {p.name: p.read_bytes() for p in self.stage.glob("*.md")
                  if p.parent == self.stage}
        self.assertEqual(first, second)
        self.assertEqual(set(first), {
            "README.en.md", "START_HERE.md",
            "THIRD_PARTY_NOTICES.md", "CHANGELOG.md"})

    def test_conflicting_root_document_is_still_refused(self):
        build_release.stage_user_docs(self.stage)
        (self.stage / "README.en.md").write_text("# conflicting\n", encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "duplicate root document: README.en.md"):
            build_release.stage_user_docs(self.stage)


if __name__ == "__main__":
    unittest.main()
