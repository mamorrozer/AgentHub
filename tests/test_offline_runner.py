# -*- coding: utf-8 -*-
"""Offline hygiene must run the same isolated unittest command as run_tests.cmd."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
RUNNER_PATH = ROOT / "tests" / "offline" / "run_offline.py"
SPEC = importlib.util.spec_from_file_location("agenthub_offline_runner", RUNNER_PATH)
OFFLINE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OFFLINE)


class OfflineRunnerTests(unittest.TestCase):
    def test_unit_suites_use_isolated_roots_and_repository_imports(self):
        calls = []

        def fake_run(cmd, cwd=ROOT, timeout=900, extra_env=None):
            calls.append((cmd, cwd, timeout, dict(extra_env or {})))
            return subprocess.CompletedProcess(cmd, 0, stdout="Ran 1 test\nOK\n", stderr="")

        inherited = {"AGENTHUB_DATA_DIR": "developer-data", "PYTHONPATH": "foreign-path"}
        with patch.dict(os.environ, inherited), patch.object(OFFLINE, "run", side_effect=fake_run):
            report = OFFLINE.Report()
            OFFLINE.check_unittests(report)

        self.assertEqual(len(calls), 2)
        command, cwd, _, env = calls[0]
        self.assertEqual(cwd, ROOT)
        self.assertIn("-t", command)
        self.assertEqual(command[command.index("-t") + 1], ".")
        self.assertEqual(env.get("AGENTHUB_DATA_ROOT_MODE"), "test")
        self.assertEqual(env.get("AGENTHUB_DATA_DIR"), "")
        self.assertTrue(env.get("AGENTHUB_TEST_DATA_ROOT"))
        self.assertIn(str(ROOT), env.get("PYTHONPATH", ""))
        self.assertIn(str(ROOT / "src"), env.get("PYTHONPATH", ""))
        self.assertEqual(report.failed, [])


if __name__ == "__main__":
    unittest.main()
