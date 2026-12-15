from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

import agenthub_data_root  # noqa: E402
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from personal import core, quota  # noqa: E402
from personal.workers import codex_bridge  # noqa: E402
from tools.engineering_ops import budget_policy, quota_state  # noqa: E402


class CommandSafetyRegressionTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(self._close_quota)

    @staticmethod
    def _close_quota():
        for item in list(quota._GATEWAYS.values()):
            item["gateway"].state.close()
        quota._GATEWAYS.clear()
        quota._RESERVATION_STATE.clear()

    def _run(self, project: Path, argv: list[str]):
        if not core.state_path(project).is_file():
            core.project_init(project, "J02 command safety")
        state = core.load_state(project)
        state["steps"][0]["acceptance_commands"] = [argv]
        core.save_state(project, state)
        return core.regress_step(project, state["steps"][0]["step_id"])

    def test_python_code_is_denied_even_when_unittest_is_a_later_argument(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-python-c-") as tmp:
            project = Path(tmp) / "project"
            project.mkdir()
            marker = project / "ran.txt"
            result = self._run(project, [sys.executable, "-c",
                                         f"from pathlib import Path; Path({str(marker)!r}).write_text('ran')",
                                         "unittest"])
            self.assertEqual(result["reason_code"], "LOCAL_REGRESSION_COMMAND_DENIED", result)
            self.assertFalse(marker.exists())

    def test_versioned_python_and_python_module_codex_are_denied(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-python-modes-") as tmp:
            project = Path(tmp) / "project"
            project.mkdir()
            for argv in (["python3.13", "-c", "print('blocked')", "unittest"],
                         [sys.executable, "-m", "codex", "unittest"]):
                result = self._run(project, list(argv))
                self.assertEqual(result["reason_code"], "LOCAL_REGRESSION_COMMAND_DENIED", result)

    def test_real_unittest_discovery_remains_available_for_interpreter_under_codex_path(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-codex-python-") as tmp:
            base = Path(tmp)
            project = base / "project"
            project.mkdir()
            tests = project / "tests"
            tests.mkdir()
            (tests / "test_ok.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n def test_ok(self): self.assertTrue(True)\n",
                encoding="utf-8")
            alias_dir = base / "codex" / "runtime"
            alias_dir.mkdir(parents=True)
            alias_name = Path(sys.executable).name
            alias = alias_dir / alias_name
            shutil.copy2(sys.executable, alias)
            venv_config = Path(sys.executable).parent.parent / "pyvenv.cfg"
            if venv_config.is_file():
                shutil.copy2(venv_config, alias_dir / "pyvenv.cfg")
            env_path = str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")
            with mock.patch.dict(os.environ, {"PATH": env_path}):
                result = self._run(project, [str(alias), "-m", "unittest", "discover",
                                             "-s", "tests", "-p", "test_ok.py", "-q"])
            self.assertEqual(result["status"], "PASSED", result)

    def test_shell_injection_and_ambiguous_executable_are_denied(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-shell-") as tmp:
            project = Path(tmp) / "project"
            project.mkdir()
            marker = project / "injected.txt"
            vectors = [["cmd.exe", "/c", f"echo injected > {marker}"], ["-m", "unittest"]]
            for argv in vectors:
                result = self._run(project, argv)
                self.assertEqual(result["reason_code"], "LOCAL_REGRESSION_COMMAND_DENIED", result)
            self.assertFalse(marker.exists())

    def test_local_partial_artifact_write_does_not_modify_project(self):
        from personal.workers.bridge import execute_step

        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-local-partial-") as tmp:
            project = Path(tmp) / "project"
            project.mkdir()
            (project / "a.txt").write_text("old-a", encoding="utf-8")
            token = uuid.uuid4().hex[:10]
            request = {
                "leader_task_id": "L-J02", "plan_id": "P-J02", "step_id": "S-J02",
                "run_id": "R-J02-" + token, "attempt_id": "A-J02-1", "task_id": "T-J02-" + token,
                "client_id": "personal-local-test", "agent": "local",
                "command": [sys.executable, "-c",
                            "from pathlib import Path; Path('a.txt').write_text('new-a')"],
                "cwd": str(project), "timeout_seconds": 30,
                "expected_artifacts": ["a.txt", "b.txt"], "prompt": "offline failure fixture",
            }
            state_root = Path(tmp) / "worker-state"
            with mock.patch.dict(os.environ, {"AGENTHUB_PERSONAL_WORKERS_STATE": str(state_root)}):
                result = execute_step(request)
            self.assertNotEqual(result["status"], "RESULT_READY", result)
            self.assertEqual(result["reason_code"], "ARTIFACT_MISSING", result)
            self.assertEqual((project / "a.txt").read_text(encoding="utf-8"), "old-a")
            self.assertTrue(list(state_root.glob("runs/*/quarantine/QUARANTINE.json")))


class QuotaBoundaryRegressionTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(CommandSafetyRegressionTests._close_quota)

    def test_grant_fails_without_existing_bucket_and_does_not_create_override(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-grant-") as tmp:
            project = Path(tmp)
            with self.assertRaises((LookupError, ValueError)):
                quota.grant(project, "unknown-client", "execute", 1)
            override = project / ".agenthub_personal" / "state" / "budget_overrides.json"
            self.assertFalse(override.exists())

    def test_direct_online_quota_requires_origin(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-origin-") as tmp:
            project = Path(tmp)
            decision = quota.acquire(entrypoint="controller", project=project,
                                     client="codex", model="codex-local", role="execute")
            self.assertFalse(decision["allowed"], decision)
            self.assertEqual(decision["reason_code"], "ORIGIN_REQUIRED")

    def test_approval_is_bound_to_project_model_and_expiry(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-approval-") as tmp:
            state = quota_state.QuotaState(str(Path(tmp) / "quota.sqlite3"), clock=lambda: 1000.0)
            config = {
                "offline": False,
                "project_allowlist": ["project-a", "project-b"],
                "model_catalog": {"codex": ["codex-local", "codex-pro"]},
                "budgets": {"codex": {"execute": 0}},
                "approvals": [{"approval_id": "approval-1", "client": "codex",
                               "model": "codex-local", "tier": "codex-local",
                               "project": "project-a", "entrypoint": "controller",
                               "expires_at": 900.0}],
            }
            gate = budget_policy.Gateway(config, state=state)
            expired = gate.decide({"entrypoint": "controller", "project": "project-a",
                                   "client": "codex", "model": "codex-local",
                                   "role": "execute"})
            self.assertFalse(expired.allowed)
            self.assertEqual(expired.code, "APPROVAL_EXPIRED")
            wrong_project = gate.decide({"entrypoint": "controller", "project": "project-b",
                                         "client": "codex", "model": "codex-local",
                                         "role": "execute", "approval_id": "approval-1"})
            self.assertFalse(wrong_project.allowed)
            wrong_model = gate.decide({"entrypoint": "controller", "project": "project-a",
                                       "client": "codex", "model": "codex-pro",
                                       "role": "execute", "approval_id": "approval-1"})
            self.assertFalse(wrong_model.allowed)
            state.close()

    def test_correct_scoped_approval_is_single_use(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-approval-positive-") as tmp:
            state = quota_state.QuotaState(str(Path(tmp) / "quota.sqlite3"))
            expires = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
            config = {
                "offline": False, "project_allowlist": ["project-a"],
                "model_catalog": {"codex": ["codex-local"]},
                "budgets": {"codex": {"execute": 0}},
                "approvals": [{"approval_id": "approval-valid", "client": "codex",
                               "model": "codex-local", "tier": "codex-local",
                               "project": "project-a", "entrypoint": "controller",
                               "expires_at": expires}],
            }
            gate = budget_policy.Gateway(config, state=state)
            request = {"entrypoint": "controller", "project": "project-a",
                       "client": "codex", "model": "codex-local", "role": "execute",
                       "approval_id": "approval-valid", "step_id": "first"}
            self.assertTrue(gate.decide(request).allowed)
            request["step_id"] = "second"
            second = gate.decide(request)
            self.assertFalse(second.allowed)
            self.assertIn(second.code, {"APPROVAL_REJECTED", "APPROVAL_CONSUMED_OR_TIER_MISMATCH"})
            state.close()

    def test_launch_reservation_cannot_be_started_twice(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-launch-once-") as tmp:
            state = quota_state.QuotaState(str(Path(tmp) / "quota.sqlite3"), clock=lambda: 1000.0)
            state.seed_budget("codex", "execute", 1)
            reservation = state.reserve(client="codex", role="execute", entrypoint="controller",
                                        project="project-a", operation_kind="model_call",
                                        request_key="once", model="codex-local")
            first = state.begin_launch(reservation["reservation_id"])
            second = state.begin_launch(reservation["reservation_id"])
            self.assertTrue(first["ok"], first)
            self.assertFalse(second["ok"], second)
            self.assertEqual(second["code"], "DUPLICATE_LAUNCH")
            state.close()


class ConfigurationConsistencyTests(unittest.TestCase):
    def test_online_worker_is_default_off_but_explicit_authorization_can_be_enabled(self):
        cfg = json.loads((ROOT / "src" / "token_saver" / "config.json").read_text(encoding="utf-8"))
        backend = cfg["agenthub_backend"]
        self.assertFalse(backend["allow_codex_worker"])
        self.assertNotIn("codex", [str(x).lower() for x in backend["external_workers"]])

    def test_mcp_server_info_matches_release_without_protocol_change(self):
        from personal.controller import mcp_server
        from personal.controller import VERSION
        self.assertEqual(mcp_server.SERVER_INFO["version"], VERSION)
        self.assertEqual(mcp_server.PROTOCOL_VERSION, "2025-06-18")

    def test_controller_plan_is_bound_to_explicit_project_and_catalog(self):
        from personal.authorization import decide
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-project-auth-") as tmp:
            project = Path(tmp) / "project"
            core.project_init(project, "project scoped policy test")
            specs = [{"step_id": "STEP-01", "role": "implement", "agent": "codex",
                      "model": "codex-local", "expected_artifacts": ["src/example.py"]}]
            with self.assertRaisesRegex(PermissionError, "PROJECT_NOT_AUTHORIZED"):
                core.build_steps(specs, project=project)
            policy = {
                "schema": "agenthub.external-workers.config/1",
                "default_project": "synthetic-project",
                "projects": {"synthetic-project": {
                    "project_id": str(project), "preferred_clients": ["codex"],
                    "codex": {"enabled": True, "default_model": "codex-local",
                              "models": ["codex-local"],
                              "capabilities": ["text", "code", "file_write", "run"]},
                }},
            }
            pd = project / ".agenthub_personal"
            pd.mkdir(parents=True, exist_ok=True)
            (pd / "worker_policy.json").write_text(
                json.dumps(policy, ensure_ascii=False), encoding="utf-8")
            planned = core.build_steps(specs, project=project)
            self.assertEqual(planned[0]["model"], "codex-local")
            with self.assertRaisesRegex(PermissionError, "MODEL_NOT_AUTHORIZED"):
                core.build_steps([{**specs[0], "model": "other-model"}], project=project)


class ArtifactTransactionRegressionTests(unittest.TestCase):
    @staticmethod
    def _sha(path: Path) -> str:
        import hashlib
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def test_failed_rollback_is_reported_as_failure_and_preserves_quarantine_evidence(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-artifact-rollback-") as tmp:
            root = Path(tmp)
            project, run_root = root / "project", root / "run"
            (project).mkdir()
            (run_root / "outputs").mkdir(parents=True)
            (project / "a.txt").write_text("old-a", encoding="utf-8")
            (project / "b.txt").write_text("old-b", encoding="utf-8")
            (run_root / "outputs" / "a.txt").write_text("new-a", encoding="utf-8")
            (run_root / "outputs" / "b.txt").write_text("new-b", encoding="utf-8")
            before = {name: self._sha(project / name) for name in ("a.txt", "b.txt")}
            records = [{"path": name, "sha256": self._sha(run_root / "outputs" / name)}
                       for name in ("a.txt", "b.txt")]
            real_replace = os.replace
            calls = 0

            def fail_commit_and_rollback(src, dst):
                nonlocal calls
                calls += 1
                if calls == 4 or calls == 5:
                    raise OSError("injected replace failure")
                return real_replace(src, dst)

            with mock.patch.object(codex_bridge.os, "replace", side_effect=fail_commit_and_rollback):
                copied, error = codex_bridge._sync_artifacts(project, run_root, records, before)
            self.assertEqual(copied, [])
            self.assertEqual(error, "ARTIFACT_ROLLBACK_FAILED")
            quarantine = list((run_root / "quarantine").rglob("*"))
            self.assertTrue(any(p.is_file() for p in quarantine), quarantine)

    def test_antigravity_missing_second_artifact_keeps_project_batch_unchanged(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-antigravity-") as tmp:
            root = Path(tmp)
            project, state_root = root / "project", root / "state"
            project.mkdir()
            (project / "a.txt").write_text("old-a", encoding="utf-8")
            (project / "b.txt").write_text("old-b", encoding="utf-8")
            task = {"leader_task_id": "L-J02", "plan_id": "P-J02", "step_id": "S-J02",
                    "run_id": "R-J02", "attempt_id": "A-J02-1", "task_id": "T-J02",
                    "client_id": "antigravity-cli", "agent": "antigravity",
                    "role": "implement", "expected_artifacts": ["a.txt", "b.txt"]}
            from agenthub_workers.ids import run_dir_name
            run_root = state_root / "runs" / run_dir_name(task)
            (run_root / "outputs").mkdir(parents=True)
            (run_root / "outputs" / "a.txt").write_text("new-a", encoding="utf-8")
            (run_root / "state.json").write_text(json.dumps({
                "status": "RESULT_READY", "request": {"model_id": "local"},
                "launch": {"conversation_id": "session-1"}, "session_id": "session-1",
                "artifacts": {"verified": False, "artifacts": [
                    {"path": "a.txt", "sha256": self._sha(run_root / "outputs" / "a.txt"), "verified": True},
                    {"path": "b.txt", "sha256": None, "verified": False, "reason": "ARTIFACT_MISSING"},
                ]},
            }), encoding="utf-8")
            verification, _ = core._antigravity_verify(project, state_root, task)
            self.assertFalse(verification["artifacts_verified"], verification)
            self.assertEqual((project / "a.txt").read_text(encoding="utf-8"), "old-a")
            self.assertEqual((project / "b.txt").read_text(encoding="utf-8"), "old-b")
            self.assertTrue((run_root / "quarantine" / "QUARANTINE.json").is_file())

    def test_antigravity_and_codex_commit_two_verified_files(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-batch-success-") as tmp:
            root = Path(tmp)
            project, state_root = root / "project", root / "state"
            project.mkdir()
            task = {"leader_task_id": "L-J02", "plan_id": "P-J02", "step_id": "S-J02",
                    "run_id": "R-J02-OK", "attempt_id": "A-J02-1", "task_id": "T-J02-OK",
                    "client_id": "antigravity-cli", "agent": "antigravity",
                    "role": "implement", "expected_artifacts": ["a.txt", "b.txt"]}
            from agenthub_workers.ids import run_dir_name
            run_root = state_root / "runs" / run_dir_name(task)
            (run_root / "outputs").mkdir(parents=True)
            for name, value in (("a.txt", "new-a"), ("b.txt", "new-b")):
                (run_root / "outputs" / name).write_text(value, encoding="utf-8")
            records = [{"path": name, "sha256": self._sha(run_root / "outputs" / name),
                        "verified": True} for name in ("a.txt", "b.txt")]
            (run_root / "state.json").write_text(json.dumps({
                "status": "RESULT_READY", "request": {"model_id": "local"},
                "launch": {"conversation_id": "session-1"}, "session_id": "session-1",
                "artifacts": {"verified": True, "artifacts": records},
            }), encoding="utf-8")
            before = {"a.txt": None, "b.txt": None}
            verification, artifacts = core._antigravity_verify(project, state_root, task, before)
            self.assertTrue(verification["artifacts_verified"], verification)
            self.assertEqual([a["verified"] for a in artifacts], [True, True])
            self.assertEqual((project / "a.txt").read_text(encoding="utf-8"), "new-a")
            self.assertEqual((project / "b.txt").read_text(encoding="utf-8"), "new-b")

    def test_codex_hash_mismatch_and_write_conflict_quarantine_without_commit(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-artifact-validate-") as tmp:
            root = Path(tmp)
            project, run_root = root / "project", root / "run"
            project.mkdir()
            (project / "a.txt").write_text("old-a", encoding="utf-8")
            (run_root / "outputs").mkdir(parents=True)
            (run_root / "outputs" / "a.txt").write_text("new-a", encoding="utf-8")
            before = {"a.txt": self._sha(project / "a.txt")}
            copied, error = codex_bridge._sync_artifacts(
                project, run_root, [{"path": "a.txt", "sha256": "0" * 64}], before)
            self.assertEqual((copied, error), ([], "TASK46_ARTIFACT_HASH_MISMATCH"))
            self.assertEqual((project / "a.txt").read_text(encoding="utf-8"), "old-a")
            self.assertTrue((run_root / "quarantine" / "QUARANTINE.json").is_file())

        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-artifact-conflict-") as tmp:
            root = Path(tmp)
            project, run_root = root / "project", root / "run"
            project.mkdir()
            (project / "a.txt").write_text("old-a", encoding="utf-8")
            (run_root / "outputs").mkdir(parents=True)
            source = run_root / "outputs" / "a.txt"
            source.write_text("new-a", encoding="utf-8")
            before = {"a.txt": self._sha(project / "a.txt")}
            real_copy = shutil.copyfile

            def edit_during_staging(src, dst):
                result = real_copy(src, dst)
                (project / "a.txt").write_text("concurrent-edit", encoding="utf-8")
                return result

            with mock.patch.object(codex_bridge.shutil, "copyfile", side_effect=edit_during_staging):
                copied, error = codex_bridge._sync_artifacts(
                    project, run_root, [{"path": "a.txt", "sha256": self._sha(source)}], before)
            self.assertEqual((copied, error), ([], "PROJECT_ARTIFACT_CHANGED_DURING_CODEX_RUN"))
            self.assertEqual((project / "a.txt").read_text(encoding="utf-8"), "concurrent-edit")
            self.assertTrue((run_root / "quarantine" / "QUARANTINE.json").is_file())

    def test_codex_stage_copy_failure_cleans_partial_stage_and_quarantines(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-j02-artifact-stage-failure-") as tmp:
            root = Path(tmp)
            project, run_root = root / "project", root / "run"
            project.mkdir()
            (project / "a.txt").write_text("old-a", encoding="utf-8")
            (run_root / "outputs").mkdir(parents=True)
            source = run_root / "outputs" / "a.txt"
            source.write_text("new-a", encoding="utf-8")
            before = {"a.txt": self._sha(project / "a.txt")}

            def partial_copy(_source, target):
                Path(target).write_text("partial", encoding="utf-8")
                raise OSError("injected stage write failure")

            with mock.patch.object(codex_bridge.shutil, "copyfile", side_effect=partial_copy):
                copied, error = codex_bridge._sync_artifacts(
                    project, run_root, [{"path": "a.txt", "sha256": self._sha(source)}], before)
            self.assertEqual((copied, error), ([], "ARTIFACT_COPY_HASH_MISMATCH"))
            self.assertEqual((project / "a.txt").read_text(encoding="utf-8"), "old-a")
            self.assertFalse(list(project.glob("*.task45.stage.*")))
            self.assertTrue((run_root / "quarantine" / "QUARANTINE.json").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
