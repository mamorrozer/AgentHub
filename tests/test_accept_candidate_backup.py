from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import accept_candidate


class BackupEvidenceTests(unittest.TestCase):
    def test_snapshot_identifier_falls_back_to_snapshot_directory_name(self) -> None:
        resolver = getattr(accept_candidate, "_snapshot_identifier", None)
        self.assertTrue(callable(resolver), "acceptance must normalize the backup snapshot identifier")
        self.assertEqual(
            resolver({"snapshot_dir": r"D:\acceptance\snapshots\snap-test-001"}),
            "snap-test-001",
        )

    def test_explicit_snapshot_identifier_is_preserved(self) -> None:
        resolver = getattr(accept_candidate, "_snapshot_identifier", None)
        self.assertTrue(callable(resolver), "acceptance must normalize the backup snapshot identifier")
        self.assertEqual(
            resolver({"snapshot_id": "stable-id", "snapshot_dir": r"D:\snapshots\other"}),
            "stable-id",
        )


    def test_missing_snapshot_identity_fails_closed(self) -> None:
        resolver = getattr(accept_candidate, "_snapshot_identifier", None)
        self.assertTrue(callable(resolver), "acceptance must normalize the backup snapshot identifier")
        with self.assertRaises(ValueError):
            resolver({})


class SyntheticProjectPolicyTests(unittest.TestCase):
    def test_declares_virtual_workers_only_without_changing_project_identity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = {"schema": "agenthub.n02.project/1", "project_id": "synthetic-preview",
                      "content_root": "files", "workflow": {"enabled": True}}
            marker_path = root / "project.json"
            marker_path.write_text(json.dumps(marker), encoding="utf-8")

            accept_candidate._declare_synthetic_project(root)

            saved = json.loads(marker_path.read_text(encoding="utf-8"))
            self.assertTrue(saved["workflow"]["fake_workers_only"])
            self.assertEqual(saved["project_id"], marker["project_id"])

    def test_refuses_unexpected_project_marker_schema(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "project.json").write_text(json.dumps({"schema": "other"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                accept_candidate._declare_synthetic_project(root)
if __name__ == "__main__":
    unittest.main()
