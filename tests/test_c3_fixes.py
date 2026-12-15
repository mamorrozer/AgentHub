# -*- coding: utf-8 -*-
"""C3 targeted regressions: artifact contract, plan-only authorization, wizard force."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from agenthub_task_center import artifact_contract


class ArtifactContractTests(unittest.TestCase):
    def test_ledger_is_authority_and_step_logs_are_not_registered(self):
        ledger = [
            {"name": "requirements.json", "step_id": "STEP-01", "rel_path": "inputs/requirements.json"},
            {"name": "app.py", "step_id": "STEP-02", "rel_path": "files/src/app.py"},
            {"name": "test_app.py", "step_id": "STEP-03", "rel_path": "files/tests/test_app.py"},
            {"name": "test_outcome.json", "step_id": "STEP-04", "rel_path": "results/test_outcome.json"},
            {"name": "test_run_stdout.log", "step_id": "STEP-04", "rel_path": "results/test_run_stdout.log"},
            {"name": "test_run_stderr.log", "step_id": "STEP-04", "rel_path": "results/test_run_stderr.log"},
            {"name": "test_results.json", "step_id": "STEP-04", "rel_path": "results/test_results.json"},
            {"name": "test_stdout.log", "step_id": "STEP-04", "rel_path": "results/test_stdout.log"},
            {"name": "test_stderr.log", "step_id": "STEP-04", "rel_path": "results/test_stderr.log"},
            {"name": "RESULT.md", "step_id": "DELIVERY", "rel_path": "RESULT.md"},
            {"name": "FINAL_DELIVERY.md", "step_id": "STEP-06", "rel_path": "results/FINAL_DELIVERY.md"},
        ]
        n04 = [
            {"name": "test_outcome.json", "rel_path": "results/test_outcome.json"},
            {"name": "L04-CHK.out", "rel_path": "results/logs/L04-CHK.out"},
            {"name": "L04-CHK.err", "rel_path": "results/logs/L04-CHK.err"},
        ]
        result = artifact_contract.select(ledger, [], n04,
                                          task_id="T1", attempt="1")
        self.assertEqual(result["basis"], "ledger")
        self.assertEqual(result["registered_count"], 11)
        self.assertEqual(result["supplementary_count"], 2)
        self.assertEqual({item["name"] for item in result["supplementary"]},
                         {"L04-CHK.out", "L04-CHK.err"})
        self.assertTrue(all(item["reason"] == "NOT_IN_N02_LEDGER"
                            for item in result["supplementary"]))

    def test_same_path_from_two_sources_is_one_artifact(self):
        ledger = [{"name": "RESULT.md", "step_id": "DELIVERY", "rel_path": "RESULT.md"}]
        n04 = [{"name": "RESULT.md", "rel_path": "./RESULT.md"}]
        result = artifact_contract.select(ledger, [], n04, task_id="T2", attempt="1")
        self.assertEqual(result["registered_count"], 1)
        self.assertEqual(result["supplementary_count"], 0)

    def test_artifact_types(self):
        self.assertEqual(artifact_contract.artifact_type("results/x.out"), "log")
        self.assertEqual(artifact_contract.artifact_type("results/logs/x.err"), "log")
        self.assertEqual(artifact_contract.artifact_type("files/src/a.py"), "source")
        self.assertEqual(artifact_contract.artifact_type("evidence/a.json"), "evidence")
        self.assertEqual(artifact_contract.artifact_type("RESULT.md"), "delivery")


class PlanOnlyAuthorizationTests(unittest.TestCase):
    def test_plan_only_allowed_for_plan_but_never_for_execution(self):
        from personal import authorization

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "demo"
            policy_dir = project / ".agenthub_personal"
            policy_dir.mkdir(parents=True)
            (policy_dir / "worker_policy.json").write_text(json.dumps({
                "schema": "agenthub.external-workers.config/1",
                "projects": {"demo": {
                    "project_id": str(project.resolve()),
                    "plan_only_clients": ["antigravity"],
                    "antigravity": {"enabled": False},
                    "local": {"enabled": True},
                }},
            }), encoding="utf-8")
            root = Path(__file__).resolve().parents[1]
            policy = authorization.load_project_policy(project, root)
            planned = authorization.evaluate(
                project=project, client="antigravity", role="implement",
                entrypoint="workflow", allow_deferred_model=True,
                project_policy=policy)
            self.assertTrue(planned["allowed"], planned)
            self.assertEqual(planned["code"], "PLAN_ONLY_PLAN_AUTHORIZED")
            executed = authorization.evaluate(
                project=project, client="antigravity", role="implement",
                entrypoint="worker", project_policy=policy)
            self.assertFalse(executed["allowed"], executed)
            self.assertEqual(executed["code"], "PLAN_ONLY_CLIENT")


class WizardForceTests(unittest.TestCase):
    def test_force_without_data_root_keeps_existing_root(self):
        from src.agenthub_install import first_run

        tree = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "program"
            root.mkdir()
            data_one = Path(tmp) / "data-one"
            shutil.copyfile(tree / "VERSION.json", root / "VERSION.json")
            shutil.copyfile(tree / "config" / "config.example.json", root / "config.example.json")
            shutil.copytree(tree / "tools" / "af05_migration" / "ahmig",
                            root / "tools" / "af05_migration" / "ahmig",
                            ignore=shutil.ignore_patterns("__pycache__"))
            previous_data_root = os.environ.get("AGENTHUB_DATA_DIR")
            os.environ["AGENTHUB_DATA_DIR"] = str(data_one)
            try:
                first = first_run.write_config(root, client="local", mode="offline",
                                               data_root=str(data_one),
                                               force=True, probe_fn=lambda *a: {"status": "AVAILABLE"})
                self.assertTrue(first["ok"], first)
                before = json.loads((root / "config" / "data_root.json").read_text(encoding="utf-8"))
                second = first_run.write_config(root, client="local", mode="offline",
                                                force=True, probe_fn=lambda *a: {"status": "AVAILABLE"})
                self.assertTrue(second["ok"], second)
                after = json.loads((root / "config" / "data_root.json").read_text(encoding="utf-8"))
                self.assertEqual(before.get("data_root"), after.get("data_root"))
                self.assertTrue(second["receipt"]["data_root"].get("conserved"))
            finally:
                if previous_data_root is None:
                    os.environ.pop("AGENTHUB_DATA_DIR", None)
                else:
                    os.environ["AGENTHUB_DATA_DIR"] = previous_data_root


if __name__ == "__main__":
    unittest.main()
