import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agenthub_install import clean_doctor, first_run, policy, venv_build  # noqa: E402


def touch_python(root: Path, version: str = "3.13.18") -> Path:
    path = root / "python.exe"
    path.write_text("", encoding="utf-8")
    return path


def fake_probe(version="3.13.18", executable=None, family="OFFICIAL"):
    return lambda path: {"ok": True, "version": version, "executable": executable or str(path),
                         "prefix": str(Path(path).parent), "family": family,
                         "meets_min_version": policy.version_tuple(version) >= (3, 10),
                         "path": str(path)}


def make_venv_tree(root: Path) -> Path:
    (root / ".venv" / "Scripts").mkdir(parents=True)
    (root / ".venv" / "pyvenv.cfg").write_text(
        "home = C:\\probe\\workbuddy\\binaries\\python\\versions\\3.13.12\n"
        "include-system-site-packages = false\nversion = 3.13.18\n", encoding="utf-8")
    touch_python(root / ".venv" / "Scripts")
    return root


class PolicyTests(unittest.TestCase):
    def test_only_verified_python_minor_series_are_supported(self):
        for version in ("3.12.10", "3.13.12"):
            self.assertEqual(policy.version_supported(version), (True, "OK"))
        for version in ("3.10.14", "3.11.9", "3.14.0"):
            self.assertFalse(policy.version_supported(version)[0], version)

    def test_classify_workbuddy(self):
        self.assertEqual(policy.classify(r"C:\Users\x\.workbuddy\binaries\python\python.exe")["family"],  # portability:ignore: synthetic WorkBuddy fixture
                         "WORKBUDDY_BUNDLED")

    def test_classify_developer_and_official(self):
        self.assertEqual(policy.classify(r"D:\AgentHub\lab\agenthub_v14\.venv\Scripts\python.exe")["family"],  # portability:ignore: dev-path rejection fixture
                         "DEVELOPER_WORKSPACE")
        self.assertEqual(policy.classify(r"C:\Program Files\Python313\python.exe")["family"], "OFFICIAL")

    def test_select_rejects_workbuddy_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = touch_python(Path(tmp))
            result = policy.select(str(path), env={}, allow_bundled=False,
                                   probe_fn=fake_probe(family="WORKBUDDY_BUNDLED"))
            self.assertEqual(result["status"], "BLOCKED")
            self.assertEqual(result["rejected"][0]["error"], "WORKBUDDY_REJECTED")

    def test_select_allows_with_explicit_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = touch_python(Path(tmp))
            result = policy.select(str(path), env={}, allow_bundled=True,
                                   probe_fn=fake_probe(family="WORKBUDDY_BUNDLED"))
            self.assertEqual(result["status"], "OK")
            self.assertTrue(result["simulated"])

    def test_select_explicit_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = touch_python(Path(tmp))
            result = policy.select(str(path), env={"AGENTHUB_PYTHON": "other"},
                                   probe_fn=fake_probe())
            self.assertEqual(result["source"], "explicit")

    def test_old_version_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = touch_python(Path(tmp))
            result = policy.select(str(path), env={}, probe_fn=fake_probe(version="3.8.10"))
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("VERSION_TOO_OLD", result["rejected"][0]["error"])

    def test_no_python_blocked(self):
        result = policy.select(None, env={}, probe_fn=lambda p: {"ok": False, "error": "NOT_FOUND"})
        self.assertEqual(result["status"], "BLOCKED")


class VenvTests(unittest.TestCase):
    def test_parse_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "requirements.lock"
            lock.write_text("# AgentHub V1.4.1 - locked\n# Target Python: 3.13.x\ncryptography==50.0.2\ncffi==2.1.1\n", encoding="utf-8")
            doc = venv_build.parse_lock(lock)
            self.assertEqual(doc["pins"]["cryptography"], "50.0.2")
            self.assertEqual(doc["target_python_hint"], "3.13")
            self.assertEqual(len(doc["sha256"]), 64)

    def test_sanitize_removes_workbuddy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_venv_tree(root)
            result = venv_build.sanitize_venv_cfg(root, r"C:\Program Files\Python313\python.exe")
            self.assertTrue(result["changed"])
            cfg = (root / ".venv" / "pyvenv.cfg").read_text(encoding="utf-8")
            self.assertNotIn("workbuddy", cfg.lower())
            self.assertIn(r"home = C:\Program Files\Python313", cfg)

    def test_dependency_split_brain(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "requirements.lock").write_text("cryptography==50.0.2\n", encoding="utf-8")
            venv = root / ".venv" / "Lib" / "site-packages"
            deps = root / "client_integration" / ".deps"
            venv.mkdir(parents=True); deps.mkdir(parents=True)
            (venv / "cryptography-50.0.2.dist-info").mkdir()
            (deps / "cryptography-49.0.0.dist-info").mkdir()
            doc = venv_build.dependency_strategy(root)
            self.assertEqual(doc["strategy"], "BLOCKED_SPLIT_BRAIN")
            self.assertFalse(doc["ok"])
            self.assertTrue(any(i["code"] == "E_DEP_SPLIT_BRAIN" for i in doc["issues"]))

    def test_dependency_venv_authoritative_when_only_venv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "requirements.lock").write_text("cryptography==50.0.2\n", encoding="utf-8")
            venv = root / ".venv" / "Lib" / "site-packages"
            venv.mkdir(parents=True)
            (venv / "cryptography-50.0.2.dist-info").mkdir()
            doc = venv_build.dependency_strategy(root)
            self.assertEqual(doc["strategy"], "VENV_AUTHORITATIVE")
            self.assertTrue(doc["ok"])


class FirstRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base / "app"
        self.data_root = base / "data"
        self.root.mkdir()
        self._previous_data_root = os.environ.get("AGENTHUB_DATA_DIR")
        os.environ["AGENTHUB_DATA_DIR"] = str(self.data_root)
        shutil.copy2(ROOT / "VERSION.json", self.root / "VERSION.json")
        shutil.copytree(ROOT / "tools" / "af05_migration" / "ahmig",
                        self.root / "tools" / "af05_migration" / "ahmig",
                        ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "config.example.json").write_text(json.dumps({
            "schema": "agenthub.personal.config/1", "mode": "PERSONAL_LOCAL",
            "agents": ["local", "doubao"], "workspace_root": "demo/workspace", "notes": []}), encoding="utf-8")

    def tearDown(self):
        if self._previous_data_root is None:
            os.environ.pop("AGENTHUB_DATA_DIR", None)
        else:
            os.environ["AGENTHUB_DATA_DIR"] = self._previous_data_root
        self.tmp.cleanup()

    def test_offline_is_default(self):
        doc = first_run.write_config(self.root, client="codex", mode="offline",
                                       data_root=str(self.data_root))
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["config"]["agents"], ["local"])
        self.assertEqual(doc["config"]["mode"], "PERSONAL_LOCAL")
        self.assertEqual(doc["receipt"]["preferred_client"], "codex")
        self.assertFalse(doc["receipt"]["online_enabled"])
        self.assertFalse(doc["receipt"]["credentials_written"])

    def test_online_enables_selected_client_only(self):
        doc = first_run.write_config(
            self.root, client="antigravity", mode="online", force=True,
            data_root=str(self.data_root),
            probe_fn=lambda _client, _root: {"status": "AVAILABLE", "detail": "synthetic test client"})
        self.assertIn("antigravity", doc["config"]["agents"])
        self.assertNotIn("codex", doc["config"]["agents"])

    def test_unknown_mode_rejected(self):
        doc = first_run.write_config(self.root, mode="turbo")
        self.assertFalse(doc["ok"])
        self.assertIn("UNKNOWN_MODE", doc["error"])

    def test_existing_config_not_overwritten(self):
        (self.root / "config.json").write_text("{}", encoding="utf-8")
        doc = first_run.write_config(self.root)
        self.assertFalse(doc["ok"])
        self.assertEqual(doc["error"], "CONFIG_EXISTS")


class DoctorStaticTests(unittest.TestCase):
    def test_credentials_detected_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".codex").mkdir()
            (root / ".codex" / "auth.json").write_text("{}", encoding="utf-8")
            self.assertIn(".codex/auth.json", clean_doctor._scan_credentials(root))

    def test_config_absent_warns_not_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = clean_doctor._config_state(Path(tmp))
            self.assertEqual(state["status"], "WARN")
            self.assertEqual(state["effective_mode"], "OFFLINE_BY_DEFAULT")


if __name__ == "__main__":
    unittest.main()
