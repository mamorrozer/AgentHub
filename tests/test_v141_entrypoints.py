# -*- coding: utf-8 -*-
"""V1.4.1 entrypoint acceptance: Codex routing + one quota ledger.

These tests never start a real model.  They assert that Controller, CLI, Panel,
Repair/Workflow and Token-Saver all route implementation work to Codex, that
executing an existing suite stays Local, and that every online send point shares
the same durable quota ledger.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

import agenthub_data_root  # noqa: E402
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TOKEN_SAVER_DIR = ROOT / "src" / "token_saver"
if str(TOKEN_SAVER_DIR) not in sys.path:
    sys.path.insert(0, str(TOKEN_SAVER_DIR))

from personal import core, quota  # noqa: E402
try:
    from agenthub_test_support import owner_enable_codex  # noqa: E402
except ModuleNotFoundError:
    from agenthub_test_support import owner_enable_codex  # noqa: E402
from personal.controller import execution, task45_tools  # noqa: E402
from personal.panel import task_store  # noqa: E402


CAPS = {
    "codex": {"available": True, "real_request_status": "VERIFIED"},
    "local": {"available": True, "real_request_status": "VERIFIED"},
}


class ControllerEntryTests(unittest.TestCase):
    def test_controller_normalizes_implement_and_repair_to_codex(self) -> None:
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(task45_tools, "_worker_caps", return_value=CAPS):
                specs = task45_tools._normalize_specs(
                    tmp,
                    [{"role": "implement", "expected_artifacts": ["src/a.py"]},
                     {"role": "repair", "expected_artifacts": ["src/a.py"]},
                     {"role": "verify", "run_only": True,
                      "expected_artifacts": ["results/verify.json"]}],
                )
        self.assertEqual([s["agent"] for s in specs], ["codex", "codex", "local"])


class CliEntryTests(unittest.TestCase):
    def test_cli_plan_accepts_codex_agent(self) -> None:
        from personal import cli

        args = cli.build_parser().parse_args(["plan", "--agents", "codex"])
        self.assertEqual(args.agents, "codex")
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            core.project_init(p, "cli codex route")
            res = core.plan_configure(p, ["codex"], None, None, None)
            self.assertTrue(res["status"] == "PLANNED")
            steps = core.load_state(p)["steps"]
            self.assertEqual({s["agent"] for s in steps if s["step_id"] in {"STEP-02", "STEP-03"}},
                             {"codex"})


class PanelEntryTests(unittest.TestCase):
    def test_panel_task_store_accepts_codex(self) -> None:
        self.assertIn("codex", task_store.AGENTS)
        self.assertTrue(task_store.AGENT_POLICY["codex"]["selectable"])
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            core.project_init(p, "panel codex route")
            res = task_store.mutate_tasks(p, "update", {
                "step_id": "STEP-02",
                "task": {"step_id": "STEP-02", "title": "Implement parser",
                         "role": "implement", "agent": "codex",
                         "expected_artifacts": ["src/parser.py"], "depends_on": ["STEP-01"]},
            })
            self.assertEqual(res["detail"].get("step_id"), "STEP-02")
            steps = core.load_state(p)["steps"]
            by_id = {s["step_id"]: s for s in steps}
            self.assertEqual(by_id["STEP-02"]["agent"], "codex")


class RepairWorkflowEntryTests(unittest.TestCase):
    def test_repair_is_codex_but_existing_test_is_local(self) -> None:
        repair = execution.select_worker("repair", allowed={"codex", "local"}, capabilities=CAPS)
        self.assertEqual(repair["agent"], "codex")
        authored = execution.select_worker("test_authoring", allowed={"codex", "local"},
                                           capabilities=CAPS)
        self.assertEqual(authored["agent"], "codex")
        existing = execution.select_worker("test", allowed={"codex", "local"},
                                           capabilities=CAPS, evidence={"run_only": True})
        self.assertEqual(existing["agent"], "local")

    def test_workflow_request_is_marked_codex(self) -> None:
        from personal.controller import controller

        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            core.project_init(p, "workflow codex route")
            from agenthub_test_support import owner_enable_codex
            owner_enable_codex(p)
            controller.task_create(p, [{"step_id": "STEP-01", "title": "Fix parser",
                                        "role": "repair", "agent": "codex",
                                        "expected_artifacts": ["src/parser.py"],
                                        "depends_on": []}], replace=True)
            step = core.load_state(p)["steps"][0]
            req = core._request_for(p, step)
        self.assertEqual(req["client_id"], "codex")
        self.assertIn("prompt", req)
        self.assertTrue(req["prompt"])


class TokenSaverEntryTests(unittest.TestCase):
    def test_token_saver_hybrid_routes_implement_to_local_under_global_forbid(self) -> None:
        # RC1.2 security contract: token_saver/config.json locks
        # security.forbid_codex=true.  The unified authorization policy denies
        # Codex for the token_saver origin, and an explicit external_workers
        # list containing "codex" is an input, not an override.  The old
        # assertion (implement -> codex) expressed the obsolete Hybrid-allow
        # contract and is therefore replaced, not weakened.
        import agenthub_backend

        selected = agenthub_backend.select_subtask_executor(
            {"id": "impl", "role": "implement", "goal": "Implement a small parser",
             "owned_paths": ["src/parser.py"]},
            {"risk": "low", "complexity": "normal"},
            "hybrid",
            external_workers=["codex", "local"],
        )
        self.assertEqual(selected["channel"], "agenthub")
        self.assertEqual(selected["agent"], "local")


class OneLedgerTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("AGENTHUB_CODEX_EXE"),
                         "codex CLI not configured; fail-closed RUNTIME_NOT_INSTALLED preserved")
    def test_all_entrypoints_share_the_same_durable_ledger(self) -> None:
        agenthub_data_root.reset_entries()
        p = Path(tempfile.mkdtemp(prefix="ah-ledger-"))
        owner_enable_codex(p)
        quota.grant(p, "codex", "execute", 1)
        denied = quota.acquire(entrypoint="cli", project=p,
                               client="antigravity-cli", model="client-default",
                               role="execute", origin="cli")
        self.assertFalse(denied["allowed"])
        quota.abort(denied, "TEST_NEVER_SENT")
        allowed = quota.acquire(entrypoint="panel", project=p,
                                client="codex", model="codex-local", role="execute",
                                origin="panel")
        self.assertTrue(allowed["allowed"])
        quota.abort(allowed, "TEST_NEVER_SENT")
        snap = quota.snapshot(p)
        db = p / ".agenthub_personal" / "state" / "quota.sqlite3"
        self.assertTrue(db.is_file())
        self.assertTrue(snap, "snapshot must be readable")
        self.assertEqual(Path(snap.get("path", db)).name, "quota.sqlite3")


if __name__ == "__main__":
    unittest.main()
