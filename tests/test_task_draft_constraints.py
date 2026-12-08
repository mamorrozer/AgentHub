from __future__ import annotations

import unittest

from agenthub_task_center.drafts import _default_constraints
from agenthub_task_center.templates import STATIC


class DraftConstraintTests(unittest.TestCase):
    def test_writable_workflow_discloses_file_changes_and_execution(self) -> None:
        constraints = _default_constraints(STATIC["A_quick_fix"])
        text = " ".join(constraints).lower()

        self.assertIn("only workflow-owned files", text)
        self.assertIn("project code may execute during verification", text)
        self.assertIn("max_model_launches=0", text)
        self.assertNotIn("no project code is executed", text)

    def test_read_only_workflow_keeps_read_only_disclosure(self) -> None:
        constraints = _default_constraints({"required_capabilities": []})
        text = " ".join(constraints).lower()

        self.assertIn("project inputs are read-only", text)
        self.assertIn("no project code is executed", text)
        self.assertNotIn("workflow-owned files", text)
        self.assertNotIn("may execute during verification", text)


if __name__ == "__main__":
    unittest.main()
