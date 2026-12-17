"""v0.5 installer recovery and side-effect-free first-run guidance."""
from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agenthub_onboarding import install_flow, paths_probe, wizard_flow


@unittest.skipUnless(os.name == "nt", "Windows entry-point contract")
class EntryPointArgumentsTests(unittest.TestCase):
    def test_missing_value_is_rejected_before_any_install_or_start(self):
        for script, argument in (("install.cmd", "--python"), ("start.cmd", "--port")):
            with self.subTest(script=script), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                shutil.copyfile(ROOT / script, root / script)
                result = subprocess.run(["cmd.exe", "/d", "/c", script, argument],
                                        cwd=root, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 2, result.stdout.decode("utf-8", "replace"))
                self.assertIn(b"E_ARGUMENT_VALUE_MISSING", result.stdout)
                self.assertEqual([p.name for p in root.iterdir()], [script])


class OnboardingReadOnlyTests(unittest.TestCase):
    def test_start_launcher_checks_the_packaged_cli_path(self):
        launcher = (ROOT / "start.cmd").read_text(encoding="utf-8")
        self.assertIn('%ROOT%src\\personal\\cli.py', launcher)
        self.assertNotIn('%ROOT%personal\\cli.py', launcher)

    def test_last_port_has_no_out_of_range_alternatives(self):
        with patch.object(paths_probe, "port_free") as check:
            self.assertEqual(paths_probe.next_free_port(65535), 0)
        check.assert_not_called()

    def test_invalid_ports_are_reported_unavailable(self):
        for port in (-1, 0, 65536):
            self.assertFalse(paths_probe.port_free(port))

    def test_writability_prediction_does_not_create_data_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "not-created" / "data"
            self.assertTrue(paths_probe._writable(target))
            self.assertFalse(target.parent.exists())

    def test_writability_prediction_preserves_existing_probe_named_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / ".af04_write_probe"
            marker.write_bytes(b"user-owned-do-not-delete")
            self.assertTrue(paths_probe._writable(Path(tmp)))
            self.assertTrue(marker.is_file())
            self.assertEqual(marker.read_bytes(), b"user-owned-do-not-delete")


class WizardCancellationTests(unittest.TestCase):
    def run_wizard(self, root, *, inputs=None, **kwargs):
        card = {"python": {"gate": {"ok": True}}, "port": {"port": 8765},
                "migration": {"supported": True}, "clients": []}
        with patch.object(wizard_flow.preflight, "build", return_value=card), \
             patch.object(wizard_flow.preflight, "render", return_value="preflight"), \
             patch.object(wizard_flow.paths_probe, "data_root_state", return_value={}), \
             patch.object(wizard_flow.paths_probe, "suggested_root", return_value=Path(root).parent / "data"), \
             patch("builtins.input", side_effect=inputs), \
             patch("agenthub_install.first_run.write_config", return_value={"ok": False, "error": "UNEXPECTED_WRITE"}) as write, \
             contextlib.redirect_stdout(io.StringIO()):
            try:
                result = wizard_flow.run(root, **kwargs)
            except ValueError as exc:
                self.fail("Invalid user input must return a stable error without a traceback: %s" % exc)
        write.assert_not_called()
        return result

    def test_eof_cancels_instead_of_accepting_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_wizard(Path(tmp) / "app", inputs=EOFError())
            self.assertEqual(result.get("code"), "E_CANCELLED_BY_USER")

    def test_keyboard_interrupt_cancels_instead_of_accepting_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_wizard(Path(tmp) / "app", inputs=KeyboardInterrupt())
            self.assertEqual(result.get("code"), "E_CANCELLED_BY_USER")

    def test_eof_at_final_confirmation_preserves_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "data"
            result = self.run_wizard(Path(tmp) / "app", data_root=str(target),
                                     inputs=["", "", "", "", "", EOFError()])
            self.assertEqual(result.get("code"), "E_CANCELLED_BY_USER")
            self.assertFalse(target.exists())

    def test_enter_at_confirmation_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "data"
            result = self.run_wizard(Path(tmp) / "app", data_root=str(target),
                                     inputs=["", "", "", "", "", ""])
            self.assertEqual(result.get("code"), "E_CANCELLED_BY_USER")
            self.assertFalse(target.exists())

    def test_invalid_interactive_port_returns_actionable_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_wizard(Path(tmp) / "app", inputs=["", "", "", "", "bad"])
            self.assertEqual(result.get("code"), "E_PORT_INVALID")

    def test_out_of_range_ports_are_rejected_without_writes(self):
        for port in (0, -1, 65536):
            with self.subTest(port=port), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "data"
                result = self.run_wizard(Path(tmp) / "app", yes=True,
                                         data_root=str(target), port=port)
                self.assertEqual(result.get("code"), "E_PORT_INVALID")
                self.assertFalse(target.exists())

    def test_dry_run_leaves_data_directory_uncreated(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "data"
            result = self.run_wizard(Path(tmp) / "app", yes=True, dry_run=True,
                                     data_root=str(target))
            self.assertTrue(result.get("dry_run"))
            self.assertFalse(target.exists())


class InstallerResumeTests(unittest.TestCase):
    def test_stale_dependency_checkpoint_cannot_skip_pip_in_recreated_venv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "wheels").mkdir()
            (root / "wheels" / "example.whl").touch()
            install_flow._save(root, {"steps": [{"step": "venv", "status": "OK"},
                                                 {"step": "deps", "status": "OK"}]})
            invocations = []

            def run_child(argv, **kwargs):
                invocations.append(argv)
                if "venv" in argv:
                    vpy = root / ".venv" / "Scripts" / "python.exe"
                    vpy.parent.mkdir(parents=True)
                    vpy.touch()
                return {"ok": True, "duration_ms": 0, "log": "fixture"}

            chosen = {"exe": sys.executable, "v": "3.12.10"}
            with patch.object(install_flow.support, "discover", return_value={"verified": chosen}), \
                 patch.object(install_flow.support, "gate", return_value={"ok": True}), \
                 patch.object(install_flow.proc, "run_bounded", side_effect=run_child), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = install_flow.run(root, doctor=False)
            self.assertTrue(result["ok"])
            pip = [argv for argv in invocations if "pip" in argv]
            self.assertEqual(len(pip), 1, "A replacement venv must install its own dependencies")
            self.assertIn("--no-index", pip[0])


if __name__ == "__main__":
    unittest.main()
