"""Distribution integrity and offline boundary contracts."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_release
import run_acceptance_tests

class FinalPackagingTests(unittest.TestCase):
    def test_repository_ci_is_excluded_and_not_required_in_distribution(self):
        self.assertIn(".github", build_release.ignored(ROOT, [".github"], ROOT))
        import runpy
        offline = runpy.run_path(str(ROOT / "tests/offline/run_offline.py"))
        self.assertNotIn(".github/workflows/offline.yml", offline["REQUIRED_FILES"])

    def test_installer_missing_offline_wheels_fails_closed(self):
        from agenthub_onboarding import install_flow
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vpy = root / ".venv/Scripts/python.exe"
            vpy.parent.mkdir(parents=True)
            vpy.touch()
            install_flow._save(root, {"steps":[{"step":"venv", "status":"OK"}]})
            chosen = {"exe": sys.executable, "v": "3.12.10"}
            with patch.object(install_flow.paths_probe, "venv_state", return_value={"present":True}), patch.object(install_flow.paths_probe, "version_facts", return_value={"version":"test", "build_id":"test"}), \
                 patch.object(install_flow.paths_probe, "path_profile", return_value={"label":"test"}), \
                 patch.object(install_flow.support, "discover", return_value={"verified":chosen}), \
                 patch.object(install_flow.support, "gate", return_value={"ok":True}), \
                 patch.object(install_flow.proc, "run_bounded", return_value={"ok":True,"duration_ms":0,"log":"test"}):
                result = install_flow.run(root, doctor=False)
            self.assertFalse(result["ok"])
            self.assertEqual(result["code"], "E_WHEELS_MISSING")

    def test_build_preserves_existing_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "stage"
            stage.mkdir()
            marker = stage / "original-evidence.txt"
            marker.write_text("retain", encoding="utf-8")
            with patch.object(build_release.shutil, "copytree", side_effect=SystemExit("test boundary")), self.assertRaises(SystemExit):
                build_release.build(ROOT, stage, "0.4.2-preview-candidate",
                                    edition="candidate", build_id="test", channel="preview")
            self.assertEqual(marker.read_text(encoding="utf-8"), "retain")

    def test_snapshot_copies_only_verified_vendor_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            files = []
            result = run_acceptance_tests.copy_browser_vendor(app, files)
            self.assertEqual(result["outcome"], "PASS")
            self.assertEqual(len(files), 115)
            self.assertFalse((app / "tools/browser/node_modules/.package-lock.json").exists())
            self.assertFalse((app / "tools/browser/node_modules/.bin").exists())

    def test_agenthub_orchestration_is_required_and_not_ignored_by_release_build(self):
        expected = {
            "src/agenthub_orchestration/__init__.py",
            "src/agenthub_orchestration/contracts.py",
            "src/agenthub_orchestration/lifecycle.py",
            "src/agenthub_orchestration/compat.py",
            "src/agenthub_orchestration/control_plane.py",
            "src/agenthub_orchestration/dispatch.py",
            "src/agenthub_orchestration/local.py",
            "src/agenthub_orchestration/resources.py",
            "src/agenthub_orchestration/runtime.py",
            "src/agenthub_model_router/resource_binding.py",
            "src/engine/_orphan_recovery.py",
            "src/engine/execution_supervisor.py",
            "src/engine/_fixture_job.py",
            "src/engine/launch_port.py",
            "src/engine/host_broker_wiring.py",
            "src/engine/_fixture_broker.py",
        }
        self.assertTrue(expected.issubset(build_release.REQUIRED_FILES))
        self.assertNotIn("agenthub_orchestration", build_release.ignored(ROOT / "src", ["agenthub_orchestration"], ROOT))
        pkg_dir = ROOT / "src" / "agenthub_orchestration"
        names = [p.name for p in pkg_dir.iterdir() if p.is_file() and p.suffix == ".py"]
        self.assertEqual(build_release.ignored(pkg_dir, names, ROOT), set())
        for rel in expected:
            self.assertTrue((ROOT / rel).is_file(), rel)

if __name__ == "__main__":
    unittest.main()
