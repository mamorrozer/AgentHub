"""Output contracts only; execution is stubbed and never grants authority."""
from __future__ import annotations

import contextlib
import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from n02 import cli


class RunOutputTests(unittest.TestCase):
    def test_non_tty_approval_refuses_before_opening_the_ledger(self):
        output = io.StringIO()
        with patch.object(cli.sys, "stdin", io.StringIO("")), \
                patch.object(cli, "open_store") as opened, contextlib.redirect_stderr(output):
            code = cli.cmd_approve(SimpleNamespace(task_id="synthetic-task", json=True), None)
        self.assertEqual(code, cli.EXIT_REFUSED)
        self.assertIn("requires a real console", output.getvalue())
        opened.assert_not_called()

    def run_command(self, status, as_json):
        bundle = {"status": status, "controller_status": "TEST_ONLY", "plan_id": "synthetic",
                  "artifacts": [{"step_id": "STEP-01", "sha256": "a" * 64, "name": "RESULT.md"}],
                  "result_rel_path": "RESULT.md", "steps": ["internal"]}
        store = Mock()
        store.task.return_value = {"project_id": "synthetic-cli-contract"}
        output = io.StringIO()
        with patch.object(cli, "open_store", return_value=store), \
                patch.object(cli.controller, "execute", return_value=bundle) as execute, \
                contextlib.redirect_stdout(output):
            code = cli.cmd_run(SimpleNamespace(task_id="synthetic-task", json=as_json),
                               SimpleNamespace(ledger="unused"))
        execute.assert_called_once()
        store.close.assert_called_once()
        return code, output.getvalue(), bundle

    def test_success_json_is_one_document(self):
        code, output, bundle = self.run_command("SUCCEEDED", True)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(json.loads(output), {k: v for k, v in bundle.items() if k != "steps"})

    def test_failure_json_keeps_nonzero_exit(self):
        code, output, _ = self.run_command("FAILED", True)
        self.assertEqual(code, cli.EXIT_REFUSED)
        self.assertEqual(json.loads(output)["status"], "FAILED")

    def test_human_output_remains_available(self):
        code, output, _ = self.run_command("SUCCEEDED", False)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("status=SUCCEEDED", output)
        self.assertIn("artifacts=1", output)
        self.assertIn("STEP-01", output)

    def test_json_before_or_after_subcommand(self):
        for argv in (["--json", "task-run", "synthetic-task"],
                     ["task-run", "synthetic-task", "--json"]):
            with self.subTest(argv=argv):
                self.assertTrue(cli.parser().parse_args(argv).json)


if __name__ == "__main__":
    unittest.main()
