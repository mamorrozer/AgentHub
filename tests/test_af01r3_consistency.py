# -*- coding: utf-8 -*-
"""AF01-R3: the four project views must agree on identity, not on a count."""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location(
    "consistency_report", ROOT / "scripts" / "consistency_report.py")
report_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(report_mod)


def _write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class ConsistencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="af01r3-cons-"))
        (self.root / "projects" / "p1").mkdir(parents=True)
        (self.root / "projects" / "v030-demo").mkdir(parents=True)

    def build(self, *, duplicate_panel: bool = False, skip_n02: bool = False,
              orphan: bool = False) -> None:
        proj = self.root / "projects" / "p1"
        _write(self.root / "s03" / "catalog.json", {"projects": {
            "prj_1": {"project_id": "prj_1", "origin": "s03_import",
                      "target": {"path": str(proj)},
                      "k07": {"project_id": "s03-a1"}}}})
        panel = [{"project_id": "prj_1", "origin": "s03_import",
                  "state_root": str(proj)},
                 {"project_id": "v030-demo", "origin": "v030_bootstrap",
                  "state_root": str(self.root / "projects" / "v030-demo")}]
        if duplicate_panel:
            panel.append({"project_id": "prj_1", "origin": "s03_import",
                          "state_root": str(proj)})
        _write(self.root / "panel" / "state" / "projects.json", {"projects": panel})
        k07 = [{"id": "s03-a1", "roots": [{"path": str(
            self.root / "projects" / ("ghost" if orphan else "p1"))}]}]
        _write(self.root / "s03" / "k07" / "projects.json", {"projects": k07})
        if not skip_n02:
            _write(self.root / "config" / "n02.json", {"projects": {
                "s03-prj-1": {"root": "projects/_n02_views/s03-prj-1"},
                "v030-demo": {"root": "projects/v030-demo"}}})

    def test_aligned_views_pass(self) -> None:
        self.build()
        (self.root / "projects" / "_n02_views" / "s03-prj-1").mkdir(parents=True)
        out = report_mod.collect(self.root)
        self.assertTrue(out["ok"], out)
        self.assertEqual(["v030-demo"], out["non_s03"])

    def test_duplicate_project_id_fails(self) -> None:
        self.build(duplicate_panel=True)
        out = report_mod.collect(self.root)
        self.assertFalse(out["ok"])
        self.assertTrue(any(d["kind"] == "duplicate_project_id" for d in out["duplicates"]))

    def test_missing_n02_entry_fails(self) -> None:
        self.build()
        (self.root / "config" / "n02.json").write_text(
            json.dumps({"projects": {"v030-demo": {"root": "projects/v030-demo"}}}),
            encoding="utf-8")
        out = report_mod.collect(self.root)
        self.assertFalse(out["ok"])
        self.assertIn("n02", out["id_differences"])

    def test_orphan_k07_root_fails(self) -> None:
        self.build(orphan=True)
        (self.root / "projects" / "_n02_views" / "s03-prj-1").mkdir(parents=True)
        out = report_mod.collect(self.root)
        self.assertFalse(out["ok"])
        self.assertTrue(any("ghost" in root for root in out["orphan_roots"]))

    def test_unconfigured_view_is_not_a_pass(self) -> None:
        self.build(skip_n02=True)
        out = report_mod.collect(self.root)
        self.assertEqual("NOT_CONFIGURED", out["views"]["n02"]["state"])


if __name__ == "__main__":
    unittest.main()
