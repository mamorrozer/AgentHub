from pathlib import Path
from unittest.mock import patch
import runpy
import unittest


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.forward=runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/agenthub-wsl"))["forward"]

    def test_catalog(self):
        self.assertEqual(self.forward(["workers","list"])[-2:],["workers","list"])

    def test_reject_shell(self):
        for arg in ("x & del","x|cmd","$(echo)","%PATH%","a\nb"):
            with self.assertRaises(ValueError):
                self.forward(["workers",arg])

    @patch("subprocess.check_output",return_value="C:\\my project\\task.json\n")
    def test_job_path(self,winpath):
        self.assertEqual(self.forward(["task.json"])[-1],"C:\\my project\\task.json")
