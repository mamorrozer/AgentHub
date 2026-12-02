# -*- coding: utf-8 -*-
"""H01 offline acceptance: one authorization decision for every entry point.

No real model, CLI or subscription probe is started.  Runtime facts are
injected fixtures; the only durable side effect is the quota ledger used by
the one integration test, which is created inside a temporary project.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from personal import authority  # noqa: E402

ENTRYPOINTS = ("cli", "mcp", "panel", "controller", "repair", "workflow",
               "token_saver")
GLOBAL = {
    "global_forbid_clients": ["codex"],
    "require_explicit_project_for_online": True,
    "require_model_for_online": True,
    "require_auth_for_online": True,
    "require_subscription_for_online": True,
    "require_runtime_verified": True,
    "require_billing_source": False,
    "allow_local_for_unknown_projects": True,
    "source": "h01-test",
}


def _project(tmp: str, *, key: str = "h01-project", clients: dict | None = None,
             preferred: list | None = None) -> Path:
    project = Path(tmp) / "project"
    project.mkdir(parents=True)
    document = {
        "schema": "agenthub.external-workers.config/1",
        "default_project": key,
        "defaults": {},
        "projects": {key: {"project_id": str(project),
                           "preferred_clients": preferred or ["codex", "local"],
                           **(clients or {})}},
    }
    policy_dir = project / ".agenthub_personal"
    policy_dir.mkdir(parents=True)
    (policy_dir / "worker_policy.json").write_text(
        json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    return project


def _doubao(**overrides) -> dict:
    cfg = {
        "enabled": True,
        "subscription_status": "available",
        "billing_source": "personal-account",
        "default_model": "seed-lite-7b",
        "models": ["seed-lite-7b"],
        "verified": True,
        "capabilities": ["text", "code", "file_write", "run"],
    }
    cfg.update(overrides)
    return cfg


def _runtime(**overrides) -> dict:
    data = {
        "installed": True,
        "executable": sys.executable,
        "executable_exists": True,
        "verified": True,
        "auth_status": "LOGGED_IN",
        "headless": True,
        "models": ["seed-lite-7b"],
    }
    data.update(overrides)
    return data


class UnknownProjectTests(unittest.TestCase):
    def test_unknown_project_online_is_denied_while_local_stays_available(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "unregistered"
            project.mkdir()
            online = authority.authorize(
                project=project, client="doubao", entrypoint="cli",
                role="implement", model="seed-lite-7b", acquire=False,
                global_policy=GLOBAL, runtime={"installed": True,
                                               "executable_exists": True,
                                               "verified": True,
                                               "auth_status": "LOGGED_IN"})
            local = authority.authorize(
                project=project, client="local", entrypoint="cli",
                role="verify", acquire=False, global_policy=GLOBAL)
        self.assertFalse(online["allowed"])
        self.assertEqual(online["code"], "PROJECT_NOT_AUTHORIZED")
        self.assertTrue(local["allowed"], local)
        self.assertEqual(local["code"], "ALLOW")

    def test_default_project_is_never_inherited(self) -> None:
        # A project-level file that lacks its own block must not silently use
        # the document's default_project block.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "broken"
            project.mkdir()
            policy_dir = project / ".agenthub_personal"
            policy_dir.mkdir(parents=True)
            (policy_dir / "worker_policy.json").write_text(json.dumps({
                "default_project": "some-other-project",
                "projects": {"some-other-project": {"doubao": _doubao()}},
            }), encoding="utf-8")
            result = authority.authorize(
                project=project, client="doubao", entrypoint="panel",
                role="implement", model="seed-lite-7b", acquire=False,
                global_policy=GLOBAL, runtime=_runtime())
        self.assertFalse(result["allowed"], result)
        self.assertEqual(result["code"], "PROJECT_POLICY_BROKEN")


class PositiveAllowTests(unittest.TestCase):
    def test_explicit_project_with_enabled_verified_client_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"doubao": _doubao()})
            result = authority.authorize(
                project=project, client="doubao", entrypoint="controller",
                role="implement", model="seed-lite-7b", acquire=False,
                global_policy=GLOBAL, runtime=_runtime())
        self.assertTrue(result["allowed"], result)
        self.assertEqual(result["code"], "ALLOW")
        self.assertTrue(result["checks"]["project"]["ok"])
        self.assertTrue(result["checks"]["runtime"]["ok"])
        self.assertTrue(result["checks"]["capability"]["ok"])
        self.assertTrue(result["checks"]["model"]["ok"])

    def test_default_model_from_project_is_used_without_silent_catalog_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"doubao": _doubao()})
            result = authority.authorize(
                project=project, client="doubao", entrypoint="mcp",
                role="implement", acquire=False, global_policy=GLOBAL,
                runtime=_runtime())
        self.assertTrue(result["allowed"], result)
        self.assertEqual(result["model"], "seed-lite-7b")

    def test_legitimate_local_task_is_not_overblocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"local": {"enabled": True}},
                               preferred=["codex", "local"])
            result = authority.authorize(
                project=project, client="local", entrypoint="workflow",
                role="verify", acquire=False, global_policy=GLOBAL)
        self.assertTrue(result["allowed"], result)
        self.assertEqual(result["model"], "local/deterministic")


class NegativePolicyTests(unittest.TestCase):
    def test_client_disabled_for_project_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"doubao": _doubao(enabled=False)})
            result = authority.authorize(
                project=project, client="doubao", entrypoint="panel",
                role="implement", model="seed-lite-7b", acquire=False,
                global_policy=GLOBAL, runtime=_runtime())
        self.assertFalse(result["allowed"], result)
        self.assertEqual(result["code"], "CLIENT_DISABLED")

    def test_missing_auth_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"doubao": _doubao()})
            result = authority.authorize(
                project=project, client="doubao", entrypoint="cli",
                role="implement", model="seed-lite-7b", acquire=False,
                global_policy=GLOBAL, runtime=_runtime(auth_status="MISSING"))
        self.assertFalse(result["allowed"], result)
        self.assertEqual(result["code"], "AUTH_NOT_READY")

    def test_unknown_subscription_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"doubao": _doubao(subscription_status="unknown")})
            result = authority.authorize(
                project=project, client="doubao", entrypoint="repair",
                role="repair", model="seed-lite-7b", acquire=False,
                global_policy=GLOBAL, runtime=_runtime())
        self.assertFalse(result["allowed"], result)
        self.assertEqual(result["code"], "SUBSCRIPTION_UNKNOWN")

    def test_unverified_runtime_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"doubao": _doubao(verified=False)})
            result = authority.authorize(
                project=project, client="doubao", entrypoint="controller",
                role="implement", model="seed-lite-7b", acquire=False,
                global_policy=GLOBAL, runtime=_runtime(verified=False))
        self.assertFalse(result["allowed"], result)
        self.assertEqual(result["code"], "RUNTIME_UNVERIFIED")

    def test_missing_executable_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"doubao": _doubao()})
            result = authority.authorize(
                project=project, client="doubao", entrypoint="controller",
                role="implement", model="seed-lite-7b", acquire=False,
                global_policy=GLOBAL, runtime=_runtime(executable="Z:/missing/doubao.exe",
                                                       executable_exists=False))
        self.assertFalse(result["allowed"], result)
        self.assertEqual(result["code"], "EXECUTABLE_MISSING")

    def test_missing_model_never_falls_back_to_first_catalog_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"doubao": _doubao(default_model="")})
            result = authority.authorize(
                project=project, client="doubao", entrypoint="cli",
                role="implement", acquire=False, global_policy=GLOBAL,
                runtime=_runtime())
        self.assertFalse(result["allowed"], result)
        self.assertEqual(result["code"], "MODEL_REQUIRED")

    def test_model_not_in_project_catalog_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"doubao": _doubao()})
            result = authority.authorize(
                project=project, client="doubao", entrypoint="cli",
                role="implement", model="invented-model", acquire=False,
                global_policy=GLOBAL, runtime=_runtime())
        self.assertFalse(result["allowed"], result)
        self.assertEqual(result["code"], "MODEL_NOT_AUTHORIZED")

    def test_missing_reasoning_tier_is_denied_when_project_requires_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"doubao": _doubao(
                reasoning_tiers=["low", "medium"], default_model="seed-lite-7b")})
            result = authority.authorize(
                project=project, client="doubao", entrypoint="cli",
                role="execute", model="seed-lite-7b", acquire=False,
                global_policy=GLOBAL, runtime=_runtime())
        self.assertFalse(result["allowed"], result)
        self.assertEqual(result["code"], "REASONING_TIER_REQUIRED")

    def test_invalid_reasoning_tier_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"doubao": _doubao(
                reasoning_tiers=["low", "medium"], default_model="seed-lite-7b")})
            result = authority.authorize(
                project=project, client="doubao", entrypoint="cli",
                role="execute", model="seed-lite-7b", reasoning_effort="max",
                acquire=False, global_policy=GLOBAL, runtime=_runtime())
        self.assertFalse(result["allowed"], result)
        self.assertEqual(result["code"], "REASONING_TIER_INVALID")


class GlobalForbidTests(unittest.TestCase):
    def test_global_forbid_applies_to_every_entrypoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"codex": {
                "enabled": True,
                "subscription_status": "available",
                "default_model": "codex-local",
                "models": ["codex-local"],
                "verified": True,
                "capabilities": ["text", "code", "file_write", "run"],
            }})
            outcomes = {}
            for entry in ENTRYPOINTS:
                outcomes[entry] = authority.authorize(
                    project=project, client="codex", entrypoint=entry,
                    role="implement", model="codex-local", acquire=False,
                    global_policy=GLOBAL, runtime=_runtime(auth_status="LOGGED_IN"))
        codes = {entry: result["code"] for entry, result in outcomes.items()}
        self.assertEqual(set(codes.values()), {"GLOBAL_CLIENT_FORBIDDEN"}, codes)
        for result in outcomes.values():
            self.assertFalse(result["allowed"])
            self.assertFalse(result["checks"]["global_forbid"]["ok"])

    def test_codex_can_run_only_when_global_forbid_is_explicitly_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"codex": {
                "enabled": True,
                "subscription_status": "available",
                "default_model": "codex-local",
                "models": ["codex-local"],
                "verified": True,
                "capabilities": ["text", "code", "file_write", "run"],
            }})
            result = authority.authorize(
                project=project, client="codex", entrypoint="cli",
                role="implement", model="codex-local", acquire=False,
                global_policy={**GLOBAL, "global_forbid_clients": []},
                runtime=_runtime(auth_status="LOGGED_IN"))
        self.assertTrue(result["allowed"], result)


class RoutingTests(unittest.TestCase):
    def test_codex_unavailable_selects_explicitly_authorized_capable_alternative(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={
                "codex": {"enabled": True, "subscription_status": "available",
                          "default_model": "codex-local", "models": ["codex-local"],
                          "verified": True},
                "workbuddy": {"enabled": True, "subscription_status": "available",
                              "default_model": "wb-default", "models": ["wb-default"],
                              "verified": True,
                              "capabilities": ["text", "code", "file_write"]},
                "local": {"enabled": True},
            }, preferred=["codex", "workbuddy", "local"])
            routed = authority.resolve_client(
                project=project, role="implement", entrypoint="controller",
                candidates=["codex", "workbuddy", "local"], global_policy=GLOBAL,
                runtime_by_client={
                    "codex": _runtime(auth_status="MISSING"),
                    "workbuddy": _runtime(models=["wb-default"], auth_status="LOGGED_IN"),
                    "local": {"installed": True, "verified": True},
                })
        self.assertTrue(routed["allowed"], routed)
        self.assertEqual(routed["agent"], "workbuddy")

    def test_codegen_is_not_silently_downgraded_to_local(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"local": {"enabled": True}},
                               preferred=["codex", "local"])
            routed = authority.resolve_client(
                project=project, role="implement", entrypoint="workflow",
                candidates=["codex", "local"], global_policy=GLOBAL,
                runtime_by_client={"local": {"installed": True, "verified": True}})
        self.assertFalse(routed["allowed"], routed)
        self.assertTrue(routed["blocked"])
        self.assertIsNone(routed["agent"])
        self.assertEqual(routed["code"], "NO_AUTHORIZED_CLIENT")
        self.assertIn("code", routed["required_capabilities"])

    def test_verify_task_can_use_local(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"local": {"enabled": True}},
                               preferred=["local"])
            routed = authority.resolve_client(
                project=project, role="verify", entrypoint="workflow",
                candidates=["local"], global_policy=GLOBAL,
                runtime_by_client={"local": {"installed": True, "verified": True}})
        self.assertTrue(routed["allowed"], routed)
        self.assertEqual(routed["agent"], "local")


class BudgetIntegrationTests(unittest.TestCase):
    @staticmethod
    def _close_quota() -> None:
        from personal import quota
        states = [entry["gateway"].state for entry in quota._GATEWAYS.values()]
        states += list(quota._RESERVATION_STATE.values())
        for state in states:
            state.close()
        quota._GATEWAYS.clear()
        quota._RESERVATION_STATE.clear()

    def test_policy_pass_then_budget_deny_uses_the_existing_gateway(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"doubao": _doubao()})
            try:
                preflight = authority.authorize(
                    project=project, client="doubao", entrypoint="token_saver",
                    role="execute", model="seed-lite-7b", acquire=False,
                    global_policy=GLOBAL, runtime=_runtime())
                with patch("personal.authorization.decide", return_value=preflight):
                    result = authority.authorize(
                        project=project, client="doubao", entrypoint="token_saver",
                        role="execute", model="seed-lite-7b", acquire=True,
                        global_policy=GLOBAL, runtime=_runtime())
                from personal import quota
                quota.abort(result.get("quota") or {}, "TEST_NEVER_SENT")
            finally:
                self._close_quota()
        self.assertFalse(result["allowed"], result)
        self.assertEqual(result["code"], "BUDGET_ZERO")
        self.assertIsNotNone(result["quota"])
        self.assertFalse(result["quota"]["allowed"])

    def test_owner_grant_makes_the_same_request_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"doubao": _doubao()})
            try:
                from personal import quota
                quota.grant(project, client="doubao", role="execute", amount=1)
                preflight = authority.authorize(
                    project=project, client="doubao", entrypoint="token_saver",
                    role="execute", model="seed-lite-7b", acquire=False,
                    global_policy=GLOBAL, runtime=_runtime())
                with patch("personal.authorization.decide", return_value=preflight):
                    result = authority.authorize(
                        project=project, client="doubao", entrypoint="token_saver",
                        role="execute", model="seed-lite-7b", acquire=True,
                        global_policy=GLOBAL, runtime=_runtime())
                self.assertTrue(result["allowed"], result)
                self.assertEqual(result["code"], "ALLOW")
                self.assertIsNotNone(result["reservation_id"])
                quota.abort(result["quota"], "TEST_NEVER_SENT")
            finally:
                self._close_quota()


class FailClosedTests(unittest.TestCase):
    def test_unknown_entrypoint_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(tmp, clients={"doubao": _doubao()})
            result = authority.authorize(
                project=project, client="doubao", entrypoint="shell_pipe",
                role="implement", model="seed-lite-7b", acquire=False,
                global_policy=GLOBAL, runtime=_runtime())
        self.assertFalse(result["allowed"])
        self.assertEqual(result["code"], "UNKNOWN_ENTRYPOINT")

    def test_local_can_run_tests_but_cannot_author_them(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "plain"
            project.mkdir()
            runner = authority.authorize(
                project=project, client="local", entrypoint="token_saver",
                role="tests", acquire=False, global_policy=GLOBAL)
            author = authority.authorize(
                project=project, client="local", entrypoint="token_saver",
                role="test_authoring", acquire=False, global_policy=GLOBAL)
        self.assertTrue(runner["allowed"], runner)
        self.assertFalse(author["allowed"], author)
        self.assertEqual(author["code"], "CAPABILITY_MISSING")

    def test_local_cannot_satisfy_code_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "plain"
            project.mkdir()
            result = authority.authorize(
                project=project, client="local", entrypoint="repair",
                role="implement", acquire=False, global_policy=GLOBAL,
                required_capabilities=("code",))
        self.assertFalse(result["allowed"])
        self.assertEqual(result["code"], "CAPABILITY_MISSING")


if __name__ == "__main__":
    unittest.main(verbosity=2)
