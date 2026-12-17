import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class AdminLayoutTests(unittest.TestCase):
    def test_admin_cli_imports_from_src_app_layout(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "agenthub_admin.py"), "--help"],
            cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("agenthub-admin", result.stdout)


if __name__ == "__main__":
    unittest.main()
