from __future__ import annotations

import json
import os
import subprocess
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
    def test_installed_backup_probe_runs_in_a_fresh_interpreter(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "data"
            root.mkdir()
            epochs = root / ".ahmig"
            epochs.mkdir()
            for name in ("authorization_epoch.json", "data_epoch.json"):
                (epochs / name).write_text('{"synthetic": true}', encoding="utf-8")
            command = (
                "import json,sys; from pathlib import Path; "
                "sys.path.insert(0, 'scripts'); "
                "from accept_candidate import _backup_restore_probe; "
                "print(json.dumps(_backup_restore_probe(Path(sys.argv[1]))))"
            )
            result = subprocess.run([sys.executable, "-B", "-c", command, str(root)],
                                    cwd=ROOT, env=dict(os.environ, PYTHONUTF8="1"),
                                    capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            evidence = json.loads(result.stdout)
            self.assertTrue(evidence["ok"])
            self.assertTrue(evidence["probe_restored"])
            self.assertTrue(evidence["tree_matches_snapshot"])
            self.assertTrue(evidence["snapshot_id"])
            self.assertEqual(evidence["rollback_state"], "ROLLED_BACK")
            self.assertEqual(evidence["authorization_epoch"], "ABSENT")
            self.assertEqual(evidence["data_epoch"], "ABSENT")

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
    def test_declares_synthetic_and_virtual_workers_only_without_changing_project_identity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = {"schema": "agenthub.n02.project/1", "project_id": "synthetic-preview",
                      "content_root": "files",
                      "workflow": {"enabled": True, "synthetic": False,
                                   "fake_workers_only": False}}
            marker_path = root / "project.json"
            marker_path.write_text(json.dumps(marker), encoding="utf-8")

            accept_candidate._declare_synthetic_project(root)

            saved = json.loads(marker_path.read_text(encoding="utf-8"))
            self.assertTrue(saved["workflow"]["synthetic"])
            self.assertTrue(saved["workflow"]["fake_workers_only"])
            self.assertEqual(saved["project_id"], marker["project_id"])
            self.assertEqual(saved["schema"], marker["schema"])
            self.assertEqual(saved["content_root"], marker["content_root"])

    def test_refuses_unexpected_project_marker_schema(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "project.json").write_text(json.dumps({"schema": "other"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                accept_candidate._declare_synthetic_project(root)
if __name__ == "__main__":
    unittest.main()
