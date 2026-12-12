"""Offline discovery must not imply login, permission or an online call."""
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from agenthub_onboarding import contracts
from src.agenthub_install import clients


class ClientDiscoveryTests(unittest.TestCase):
    def test_installer_sees_user_cli_without_path_or_gui(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {
                "LOCALAPPDATA": td, "AGENTHUB_AGY_EXE": "", "PATH": ""}):
            root = Path(td)
            (root / "Antigravity.exe").touch()
            self.assertEqual(clients.probe_antigravity(root)["status"], "NOT_INSTALLED")
            binary = root / "agy" / "bin" / "agy.exe"
            binary.parent.mkdir(parents=True)
            binary.touch()
            self.assertEqual(clients.probe_antigravity(root)["executable"], str(binary))
            override = root / "agy.exe"
            override.touch()
            os.environ["AGENTHUB_AGY_EXE"] = str(override)
            self.assertEqual(clients.probe_antigravity(root)["executable"], str(override))

    def test_codex_login_not_inferred_from_a_file(self):
        with patch.object(clients, "_which", return_value="codex.exe"), patch.object(
                Path, "is_file", side_effect=AssertionError("no account file probes")):
            self.assertEqual(clients.probe_codex()["auth_state"], "UNVERIFIED")

    def test_collab_distinguishes_auth_from_outage(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            config = root / "config"
            config.mkdir()
            url = "http://127.0.0.1:1/"
            (config / "collab_entry.json").write_text(json.dumps({
                "schema": contracts.SCHEMA_COLLAB, "entry_url": url}), encoding="utf-8")
            for code, state in ((401, "AUTH_REQUIRED"), (403, "ACCESS_DENIED"), (503, "UNREACHABLE")):
                with self.subTest(code=code), patch.object(contracts.urllib.request, "urlopen",
                        side_effect=urllib.error.HTTPError(url, code, "test", {}, None)):
                    self.assertEqual(contracts.collab_entry(root, None)["state"], state)

    def test_provider_version_matches_pin_without_claiming_model_execution(self):
        import hashlib
        from l01 import provider_discovery as discover
        with tempfile.TemporaryDirectory() as td:
            binary = Path(td) / "fixture.exe"
            binary.write_bytes(b"version fixture")
            options = dict(executable=binary, require_pin=True,
                           expected_sha256=hashlib.sha256(binary.read_bytes()).hexdigest())
            for fn, raw, expected in [
                (discover.discover_antigravity_cli, "1.5.29", "1.5.29"),
                (discover.discover_codex_cli, "codex-cli 0.146.0", "0.146.0"),
                (discover.discover_codex_cli, "codex-cli 0.146.0", "codex-cli 0.146.0"),
            ]:
                with self.subTest(raw=raw, expected=expected), patch.object(
                        discover, "_run_readonly", return_value={
                            "exit_code": 0, "stdout": raw, "stderr": ""}) as probe:
                    status = fn(**options, expected_version=expected)
                    self.assertTrue(status["ok"], status)
                    self.assertTrue(status["version_ok"])
                    self.assertFalse(status["execution_verified"])
                    self.assertEqual(status["model_requests"], 0)
                    probe.reset_mock()
                    status = fn(**options, expected_version="0.0.1")
                    self.assertFalse(status["version_ok"])
                    self.assertEqual(status["code"], "VERSION_MISMATCH")
                    self.assertEqual(probe.call_count, 1)

    def test_locate_agy_cli_prefers_localappdata_over_stale_ancestor_tools(self):
        import shutil
        from antigravity_worker import discovery

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            stale_ancestor = root / "workspace" / "tools" / "agy" / "bin" / "agy.exe"
            stale_ancestor.parent.mkdir(parents=True)
            stale_ancestor.write_bytes(b"stale")

            official_user = root / "localappdata" / "agy" / "bin" / "agy.exe"
            official_user.parent.mkdir(parents=True)
            official_user.write_bytes(b"official")

            nested_file = root / "workspace" / "personal" / "install" / "app" / "antigravity" / "src" / "antigravity_worker" / "discovery.py"
            nested_file.parent.mkdir(parents=True)
            nested_file.write_text("# stub\n", encoding="utf-8")
            app_bundled = root / "workspace" / "personal" / "install" / "app" / "tools" / "agy" / "bin" / "agy.exe"

            with patch.dict(os.environ, {"LOCALAPPDATA": str(root / "localappdata"), "AGENTHUB_AGY_EXE": "", "PATH": ""}), \
                    patch.object(shutil, "which", return_value=None), \
                    patch("agenthub_workers.provider_config.get_provider_override", return_value={}), \
                    patch.object(discovery, "__file__", str(nested_file)), \
                    patch.object(discovery, "DEFAULT_STANDALONE_AGY", app_bundled):
                self.assertEqual(discovery.locate_agy_cli(), official_user.resolve())

                app_bundled.parent.mkdir(parents=True)
                app_bundled.write_bytes(b"bundled")
                self.assertEqual(discovery.locate_agy_cli(), app_bundled.resolve())

                app_bundled.unlink()
                official_user.unlink()
                self.assertEqual(discovery.locate_agy_cli(), stale_ancestor.resolve())
