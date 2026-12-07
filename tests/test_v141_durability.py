# -*- coding: utf-8 -*-
"""V1.4.1 durability: quota, cooldown and task state survive process restart."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import agenthub_data_root  # noqa: E402
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from personal import core, quota  # noqa: E402
try:
    from agenthub_test_support import owner_enable_codex  # noqa: E402
except ModuleNotFoundError:
    from agenthub_test_support import owner_enable_codex  # noqa: E402

CHILD = """
import json, sys
sys.path.insert(0, {root!r})
from personal import quota
d = quota.acquire(entrypoint="controller", project=sys.argv[1], client="codex", model="codex-local", role="execute", origin="controller")
c = quota.complete(d)
print(json.dumps({{"allowed": d["allowed"], "commit_ok": c.get("ok")}}))
"""


def _codex_bucket(snapshot: dict) -> dict:
    rows = [b for b in snapshot["buckets"]
            if b["client"] == "codex" and b["role"] == "execute"]
    if not rows:
        raise AssertionError("codex/execute bucket missing: %r" % (snapshot["buckets"],))
    return rows[0]


class CrossProcessLedgerTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("AGENTHUB_CODEX_EXE"),
                         "codex CLI not configured; fail-closed RUNTIME_NOT_INSTALLED preserved")
    def test_child_commit_is_visible_to_parent_and_after_cache_reset(self) -> None:
        agenthub_data_root.reset_entries()
        p = Path(tempfile.mkdtemp(prefix="ah-durable-"))
        owner_enable_codex(p)
        quota.snapshot(p)  # open a parent-side gateway first
        quota.grant(p, "codex", "execute", 1)  # explicit owner grant; no default budget
        script = p / "_child_quota.py"
        script.write_text(CHILD.format(root=str(ROOT)), encoding="utf-8")
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", str(script), str(p)],
                              cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(data["allowed"], data)
        self.assertTrue(data["commit_ok"], data)

        snap = quota.snapshot(p)
        self.assertEqual(_codex_bucket(snap)["spent"], 1)

        quota._GATEWAYS.clear()  # simulate restart: rebuild Gateway from sqlite
        snap2 = quota.snapshot(p)
        self.assertEqual(_codex_bucket(snap2)["spent"], 1)

    def test_cooldown_survives_restart(self) -> None:
        agenthub_data_root.reset_entries()
        p = Path(tempfile.mkdtemp(prefix="ah-cooldown-"))
        quota.circuit_failure(p, "codex", "DETERMINISTIC")
        self.assertFalse(quota.circuit_allow(p, "codex")["allowed"])
        quota._GATEWAYS.clear()
        again = quota.circuit_allow(p, "codex")
        self.assertFalse(again["allowed"])
        self.assertEqual(again["state"], "OPEN")
        self.assertGreater(again["retry_after"], 0)


class TaskStateDurabilityTests(unittest.TestCase):
    def test_task_state_reloads_from_disk(self) -> None:
        agenthub_data_root.reset_entries()
        p = Path(tempfile.mkdtemp(prefix="ah-state-"))
        core.project_init(p, "durable task state")
        from agenthub_test_support import owner_enable_codex
        owner_enable_codex(p)
        from personal.controller import controller

        controller.task_create(p, [{"step_id": "STEP-01", "title": "Fix",
                                    "role": "repair", "agent": "codex",
                                    "expected_artifacts": ["src/app.py"],
                                    "depends_on": []}], replace=True)
        first = core.load_state(p)
        second = core.load_state(p)
        self.assertEqual([s["step_id"] for s in first["steps"]], ["STEP-01"])
        self.assertEqual(first["steps"][0]["agent"], "codex")
        self.assertEqual(second["steps"][0]["step_id"], "STEP-01")


if __name__ == "__main__":
    unittest.main()
