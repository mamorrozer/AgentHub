# -*- coding: utf-8 -*-
"""H01 offline entrypoint guard tests: Controller preflight and bridge guard."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from personal import core  # noqa: E402
from personal.controller import controller  # noqa: E402
from personal.workers import bridge  # noqa: E402


def _project(tmp: str) -> Path:
    project = Path(tmp) / "project"
    project.mkdir(parents=True)
    policy_dir = project / ".agenthub_personal"
    policy_dir.mkdir(parents=True)
    key = "guard-project"
    document = {
        "schema": "agenthub.external-workers.config/1",
        "default_project": key,
        "projects": {
            key: {
                "project_id": str(project),
                "preferred_clients": ["codex", "local"],
                "codex": {
                    "enabled": True,
                    "installed": True,
                    "executable": sys.executable,
                    "auth_status": "ready",
                    "subscription_status": "available",
                    "verified": False,
                    "default_model": "codex-local",
                    "models": ["codex-local"],
                },
                "local": {"enabled": True},
            }
        },
    }
    (policy_dir / "worker_policy.json").write_text(
        json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return project


class ControllerPreflightTests(unittest.TestCase):
    def test_codex_step_is_blocked_before_any_cli_launch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp)
            core.project_init(project, "H01 controller preflight")
            created = controller.task_create(project, [{
                "step_id": "STEP-01", "title": "Implement parser",
                "role": "implement", "agent": "codex",
                "expected_artifacts": ["src/parser.py"], "depends_on": [],
            }], replace=True)
            self.assertTrue(created["ok"], created)
            discovery = {"installed": True, "executable": sys.executable,
                         "auth_status": "ready", "subscription_status": "available",
                         "billing_source": "test-fixture", "verified": False}
            with mock.patch("personal.authorization._discovery_record",
                            return_value=discovery):
                dispatched = controller.dispatch_batch(project, wait=True, timeout=5)
            state = core.load_state(project)
        self.assertTrue(dispatched["ok"], dispatched)
        self.assertTrue(dispatched["wait"]["finished"], dispatched)
        self.assertEqual(state["steps"][0]["status"], "BLOCKED")
        self.assertIn(state["steps"][0]["reason_code"],
                      {"RUNTIME_UNVERIFIED", "RUNTIME_NOT_INSTALLED"})


class AuthorityUnavailableTests(unittest.TestCase):
    def test_antigravity_guard_fails_closed_when_authority_is_missing(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            core.project_init(project, "H01 authority import failure")
            import personal
            from personal import authorization  # ensure the package binding exists before removal
            with mock.patch.object(personal, "authorization", None):
                guard = core._antigravity_guard(
                    project, {"agent": "antigravity", "entrypoint": "antigravity"})
        self.assertIsNotNone(guard)
        self.assertEqual(guard["blocked"]["reason_code"], "AUTHORIZATION_UNAVAILABLE")


class BridgeGuardTests(unittest.TestCase):
    def test_unknown_project_online_client_is_blocked_before_quota(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "unregistered"
            project.mkdir()
            guard = bridge._begin_external_guard({
                "agent": "doubao", "project": str(project),
                "model": "seed-lite-7b", "role": "implement",
                "entrypoint": "cli",
            })
        self.assertIsNotNone(guard)
        self.assertEqual(guard["blocked"]["status"], "BLOCKED")
        self.assertEqual(guard["blocked"]["reason_code"], "PROJECT_NOT_AUTHORIZED")

    def test_unverified_codex_is_blocked_at_the_bridge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp)
            discovery = {"installed": True, "executable": sys.executable,
                         "auth_status": "ready", "subscription_status": "available",
                         "billing_source": "test-fixture", "verified": False}
            with mock.patch("personal.authorization._discovery_record",
                            return_value=discovery):
                guard = bridge._begin_external_guard({
                    "agent": "codex", "project": str(project),
                    "model": "codex-local", "role": "implement",
                    "entrypoint": "controller",
                })
        self.assertIsNotNone(guard)
        self.assertEqual(guard["blocked"]["reason_code"], "RUNTIME_UNVERIFIED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
