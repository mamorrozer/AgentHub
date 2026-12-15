import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools" / "af05_migration"))

from agenthub_install import first_run  # noqa: E402
from ahmig import upgrade  # noqa: E402


class FirstRunAF05InitializationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.app = base / "app"
        self.data_root = base / "data"
        self.app.mkdir()
        self._previous_data_root = os.environ.get("AGENTHUB_DATA_DIR")
        os.environ["AGENTHUB_DATA_DIR"] = str(self.data_root)
        shutil.copy2(ROOT / "config" / "config.example.json", self.app / "config.example.json")
        shutil.copy2(ROOT / "VERSION.json", self.app / "VERSION.json")
        shutil.copytree(
            ROOT / "tools" / "af05_migration" / "ahmig",
            self.app / "tools" / "af05_migration" / "ahmig",
            ignore=shutil.ignore_patterns("__pycache__"))

    def tearDown(self):
        if self._previous_data_root is None:
            os.environ.pop("AGENTHUB_DATA_DIR", None)
        else:
            os.environ["AGENTHUB_DATA_DIR"] = self._previous_data_root
        self.tmp.cleanup()

    def test_fresh_data_root_gets_authorization_epoch(self):
        result = first_run.write_config(
            self.app, client="local", mode="offline", data_root=str(self.data_root))

        self.assertTrue(result["ok"])
        marker = self.data_root / ".ahmig" / "authorization_epoch.json"
        self.assertTrue(marker.is_file(), "fresh setup left task authorization fail-closed")
        verified = upgrade({"mode": "verify", "data_root": str(self.data_root),
                            "app_root": str(self.app)})
        self.assertTrue(verified["ok"], verified)
        self.assertEqual(verified["authorization_gate"]["denied"], 0)

    def test_fresh_v051_candidate_data_root_gets_authorization_epoch(self):
        version = json.loads((self.app / "VERSION.json").read_text(encoding="utf-8"))
        version.update({
            "version": "0.5.1-preview-candidate",
            "build_id": "v051-first-run-test",
        })
        (self.app / "VERSION.json").write_text(
            json.dumps(version, ensure_ascii=False), encoding="utf-8")

        result = first_run.write_config(
            self.app, client="local", mode="offline", data_root=str(self.data_root))

        self.assertTrue(result["ok"], result)
        marker = self.data_root / ".ahmig" / "authorization_epoch.json"
        self.assertTrue(marker.is_file(), "v0.5.1 fresh setup left task authorization fail-closed")
        verified = upgrade({"mode": "verify", "data_root": str(self.data_root),
                            "app_root": str(self.app)})
        self.assertTrue(verified["ok"], verified)
        self.assertEqual(verified["authorization_gate"]["denied"], 0)

    def test_existing_data_root_is_not_initialized_or_rewritten(self):
        self.data_root.mkdir()
        sentinel = self.data_root / "owner-data.txt"
        sentinel.write_bytes(b"preserve existing user data")

        result = first_run.write_config(
            self.app, client="local", mode="offline", data_root=str(self.data_root))

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "DATA_ROOT_MIGRATION_REQUIRED")
        self.assertEqual(sentinel.read_bytes(), b"preserve existing user data")
        self.assertFalse((self.data_root / ".ahmig").exists())
        self.assertFalse((self.data_root / "data_root.meta.json").exists())

    def test_verified_existing_data_root_rebinds_build_metadata(self):
        self.data_root.mkdir()
        version = json.loads((self.app / "VERSION.json").read_text(encoding="utf-8"))
        (self.data_root / "data_root.meta.json").write_text(json.dumps({
            "schema": "agenthub.data-root/1", "product": "AgentHub",
            "version": version["version"], "build_id": version["build_id"]}),
            encoding="utf-8")
        migrated = upgrade({"mode": "apply", "data_root": str(self.data_root),
                            "app_root": str(self.app), "target_build": version["build_id"]})
        self.assertTrue(migrated["ok"], migrated)
        meta = {"schema": "agenthub.data-root/1", "product": "AgentHub",
                "version": version["version"], "build_id": "previous-preview-build"}
        (self.data_root / "data_root.meta.json").write_text(
            __import__("json").dumps(meta), encoding="utf-8")

        result = first_run.write_config(
            self.app, client="local", mode="offline", force=True,
            data_root=str(self.data_root))

        self.assertTrue(result["ok"], result)
        refreshed = json.loads(
            (self.data_root / "data_root.meta.json").read_text(encoding="utf-8"))
        self.assertEqual(refreshed["build_id"], version["build_id"])


if __name__ == "__main__":
    unittest.main()
