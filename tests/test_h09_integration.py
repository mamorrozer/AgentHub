"""H09 regressions: project authority, durable launch lifecycle, and no replay."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class AuthorityIntegrationTests(unittest.TestCase):
    def _project(self, root: Path, client: str = "codex") -> Path:
        project = root / "project"
        policy_dir = project / ".agenthub_personal"
        policy_dir.mkdir(parents=True)
        policy = {
            "schema": "agenthub.external-workers.config/1",
            "projects": {project.name: {
                "project_id": str(project),
                "preferred_clients": [client, "local"],
                client: {
                    "enabled": True,
                    "subscription_status": "available",
                    "billing_source": "owner-enabled-account",
                    "default_model": "codex-local",
                    "models": ["codex-local"],
                    "verified": True,
                    "capabilities": ["text", "code", "file_write", "run", "review"],
                },
                "local": {"enabled": True},
            }}}
        (policy_dir / "worker_policy.json").write_text(
            json.dumps(policy), encoding="utf-8")
        return project

    def test_local_cannot_be_selected_for_code_generation(self):
        from personal import authority

        with tempfile.TemporaryDirectory() as tmp:
            result = authority.resolve_client(
                project=Path(tmp) / "unknown-project", role="implement",
                candidates=["local"],
                global_policy={"global_forbid_clients": [],
                               "require_explicit_project_for_online": True})
        self.assertFalse(result["allowed"], result)
        self.assertEqual(result["code"], "NO_AUTHORIZED_CLIENT")

    def test_owner_enabled_codex_remains_available_for_project_code(self):
        from personal import authority

        runtime = {"installed": True, "executable": sys.executable,
                   "executable_exists": True, "verified": True,
                   "auth_status": "LOGGED_IN", "headless": True,
                   "models": ["codex-local"]}
        policy = {"global_forbid_clients": [],
                  "require_explicit_project_for_online": True,
                  "require_model_for_online": True,
                  "require_auth_for_online": True,
                  "require_subscription_for_online": True,
                  "require_runtime_verified": True}
        with tempfile.TemporaryDirectory() as tmp:
            project = self._project(Path(tmp))
            decision = authority.evaluate(
                project=project, client="codex", entrypoint="controller",
                role="implement", model="codex-local", root=ROOT,
                global_policy=policy, runtime=runtime)
        self.assertTrue(decision["allowed"], decision)


class LifecycleIntegrationTests(unittest.TestCase):
    def test_long_running_gateway_observes_cli_grant(self):
        from personal import quota
        try:
            from agenthub_test_support import owner_enable_codex
        except ModuleNotFoundError:
            from agenthub_test_support import owner_enable_codex

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "project"
            owner_enable_codex(project)
            # Simulate the long-running Panel loading its Gateway before the
            # short-lived CLI process grants budget.
            quota.snapshot(project)
            child = (
                "import sys; from pathlib import Path; "
                "from personal import quota; "
                "print(quota.grant(Path(sys.argv[1]), 'codex', 'execute', 1)['granted'])"
            )
            env = os.environ.copy()
            env["PYTHONPATH"] = str(ROOT)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            result = subprocess.run(
                [sys.executable, "-c", child, str(project)], cwd=ROOT,
                env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "1")

            with patch("personal.authorization.decide", return_value={
                    "allowed": True, "client": "codex", "client_family": "codex",
                    "entrypoint": "panel", "role": "execute", "model": "codex-local"}):
                decision = quota.acquire(
                    entrypoint="panel", project=project, client="codex",
                    model="codex-local", role="execute", step_id="panel-after-cli-grant",
                    origin="panel")

        self.assertTrue(decision["allowed"], decision)

    def test_started_reservation_cannot_be_refunded_and_uncertain_stays_reserved(self):
        from tools.engineering_ops.quota_state import QuotaState

        with tempfile.TemporaryDirectory() as tmp:
            with QuotaState(Path(tmp) / "ledger.sqlite") as ledger:
                ledger.seed_budget("fake", "execute", 1)
                reservation = ledger.reserve(
                    client="fake", role="execute", entrypoint="test",
                    project="test-project", operation_kind="model_call",
                    request_key="started-once")
                rid = reservation["reservation_id"]
                self.assertTrue(ledger.begin_launch(rid)["ok"])
                self.assertFalse(ledger.release(rid, "CANCELLED")["ok"])
                self.assertTrue(ledger.confirm_started(rid)["ok"])
                self.assertTrue(ledger.uncertain(rid)["ok"])
                self.assertFalse(ledger.resolve(
                    rid, "not_started", evidence="cannot prove no launch")["ok"])
                self.assertEqual(ledger.snapshot()["buckets"][0]["reserved"], 1)
                self.assertTrue(ledger.resolve(
                    rid, "consumed", evidence="durable started record")["ok"])
                bucket = ledger.snapshot()["buckets"][0]
                self.assertEqual((bucket["reserved"], bucket["spent"]), (0, 1))

    def test_uncertain_step_cannot_be_requeued_by_repair(self):
        from personal import core

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "uncertain"
            core.project_init(project, "H09 uncertain repair regression")
            state = core.load_state(project)
            step = state["steps"][0]
            step.update(status="UNCERTAIN", quota_reservation_id=98765,
                        error="outcome requires reconciliation")
            core.save_state(project, state)
            try:
                result = core.repair_step(project, step["step_id"], prompt="retry")
            except (PermissionError, ValueError) as exc:
                self.assertIn("reconcil", str(exc).lower())
                result = None
            after = core.load_state(project)
        self.assertEqual(after["steps"][0]["status"], "UNCERTAIN")
        self.assertEqual(after["steps"][0]["quota_reservation_id"], 98765)
        if isinstance(result, dict):
            self.assertIn(result.get("status"), {"BLOCKED", "UNCERTAIN"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
