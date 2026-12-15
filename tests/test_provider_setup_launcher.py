"""Regression contract for the Windows Provider setup launcher."""

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "scripts" / "bin" / "provider-setup.cmd"


class ProviderSetupLauncherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = LAUNCHER.read_text(encoding="utf-8")

    def test_virtualenv_python_path_is_quoted(self):
        self.assertIn('if exist "%PYEXE%" goto use_venv', self.script)
        self.assertIn(
            '"%PYEXE%" -B -X utf8 -m agenthub_workers.provider_cli %*',
            self.script,
        )
        self.assertNotIn(
            "\n%PYEXE% -B -X utf8 -m agenthub_workers.provider_cli",
            self.script,
        )

    def test_py_launcher_fallback_remains_a_separate_command(self):
        self.assertIn(
            "py -3.12 -B -X utf8 -m agenthub_workers.provider_cli %*",
            self.script,
        )
        self.assertIn("exit /b %ERRORLEVEL%", self.script)


if __name__ == "__main__":
    unittest.main()
