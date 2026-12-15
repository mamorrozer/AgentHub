# -*- coding: utf-8 -*-
"""H01 RC1.2 regression tests for the seven reviewed authorization defects.

All tests are offline: project policies and runtime facts are fixtures, no
process is launched, no subscription or auth probe is run.
"""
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

from personal import authorization, authority  # noqa: E402
try:
    from tests.test_h01_authority import _doubao, _runtime  # noqa: E402
except ModuleNotFoundError:
    from test_h01_authority import _doubao, _runtime  # noqa: E402

GLOBAL = {
    "global_forbid_clients": [],
    "origin_forbid_clients": {},
    "require_explicit_project_for_online": True,
    "require_model_for_online": True,
    "require_auth_for_online": True,
    "require_subscription_for_online": True,
    "require_runtime_verified": True,
    "require_billing_source": False,
    "allow_local_for_unknown_projects": True,
    "source": "h01-regression",
}


def _codex(**overrides) -> dict:
    cfg = {
        "enabled": True,
        "subscription_status": "available",
        "billing_source": "personal-account",
        "default_model": "codex-local",
        "models": ["codex-local"],
        "verified": True,
        "capabilities": ["text", "code", "file_write", "run"],
    }
    cfg.update(overrides)
    return cfg


def _policy_project(tmp: str, *, key: str = "h01-regression",
                    clients: dict | None = None, project_id: str | None = None) -> Path:
    project = Path(tmp) / "project"
    project.mkdir(parents=True)
    document = {
        "schema": "agenthub.external-workers.config/1",
        "default_project": key,
        "defaults": {},
        "projects": {key: {"project_id": project_id or str(project),
                           "preferred_clients": ["codex", "local"],
                           **(clients or {})}},
    }
    policy_dir = project / ".agenthub_personal"
    policy_dir.mkdir(parents=True)
    (policy_dir / "worker_policy.json").write_text(
        json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    return project


class ProjectIdentityTests(unittest.TestCase):
    def test_same_basename_does_not_inherit_path_like_project_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_a = root / "A" / "same"
            project_b = root / "B" / "same"
            project_a.mkdir(parents=True)
            project_b.mkdir(parents=True)
            document = {
                "schema": "agenthub.external-workers.config/1",
                "default_project": "same",
                "projects": {"same": {
                    "project_id": str(project_b),
                    "preferred_clients": ["doubao", "local"],
                    "doubao": _doubao(),
                }},
            }
            for project in (project_a, project_b):
                policy_dir = project / ".agenthub_personal"
                policy_dir.mkdir(parents=True)
                (policy_dir / "worker_policy.json").write_text(
                    json.dumps(document, ensure_ascii=False), encoding="utf-8")
            a = authority.evaluate(
                project=project_a, client="doubao", entrypoint="cli",
                role="implement", model="seed-lite-7b",
                global_policy=GLOBAL, runtime=_runtime())
            b = authority.evaluate(
                project=project_b, client="doubao", entrypoint="cli",
                role="implement", model="seed-lite-7b",
                global_policy=GLOBAL, runtime=_runtime())
        self.assertFalse(a["allowed"], a)
        self.assertEqual(a["code"], "PROJECT_POLICY_BROKEN")
        self.assertTrue(b["allowed"], b)


class RuntimeOverridesConfigTests(unittest.TestCase):
    def test_runtime_expired_subscription_beats_stale_config_available(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _policy_project(tmp, clients={"doubao": _doubao(
                subscription_status="available")})
            result = authority.evaluate(
                project=project, client="doubao", entrypoint="cli",
                role="implement", model="seed-lite-7b",
                global_policy=GLOBAL,
                runtime=_runtime(subscription_status="expired"))
        self.assertFalse(result["allowed"], result)
        self.assertEqual(result["code"], "SUBSCRIPTION_INVALID")

    def test_runtime_verified_false_beats_stale_config_verified_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _policy_project(tmp, clients={"doubao": _doubao(verified=True)})
            result = authority.evaluate(
                project=project, client="doubao", entrypoint="cli",
                role="implement", model="seed-lite-7b",
                global_policy=GLOBAL, runtime=_runtime(verified=False))
        self.assertFalse(result["allowed"], result)
        self.assertEqual(result["code"], "RUNTIME_UNVERIFIED")


class RoleCapabilityTests(unittest.TestCase):
    def test_code_aliases_are_blocked_for_local_but_run_roles_are_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "plain"
            project.mkdir()
            blocked = {}
            for role in ("implement", "code", "repair", "test_authoring",
                         "complex_coding", "simple_implementation"):
                blocked[role] = authority.evaluate(
                    project=project, client="local", entrypoint="controller",
                    role=role, global_policy=GLOBAL)
            allowed = {
                role: authority.evaluate(
                    project=project, client="local", entrypoint="controller",
                    role=role, global_policy=GLOBAL)
                for role in ("verify", "tests")
            }
        for role, result in blocked.items():
            self.assertFalse(result["allowed"], (role, result))
            self.assertEqual(result["code"], "CAPABILITY_MISSING")
        for role, result in allowed.items():
            self.assertTrue(result["allowed"], (role, result))

    def test_explicit_local_alone_does_not_skip_code_capability(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "plain"
            project.mkdir()
            no_demo = authority.evaluate(
                project=project, client="local", entrypoint="controller",
                role="implement", explicit_local=True, global_policy=GLOBAL)
            selected_local = authority.evaluate(
                project=project, client="local", entrypoint="controller",
                role="implement", explicit_local=True, global_policy=GLOBAL)
        self.assertFalse(no_demo["allowed"], no_demo)
        self.assertEqual(no_demo["code"], "CAPABILITY_MISSING")
        self.assertFalse(selected_local["allowed"], selected_local)


class PolicySourceTests(unittest.TestCase):
    def test_default_token_saver_requires_explicit_handoff_gates(self) -> None:
        policy = authorization.load_global_policy(ROOT)
        self.assertEqual(policy["global_forbid_clients"], [])
        self.assertNotIn("codex", policy.get("origin_forbid_clients", {}).get("token_saver", []))
        token_config = json.loads((ROOT / "src" / "token_saver" / "config.json").read_text(encoding="utf-8"))
        self.assertTrue(token_config["security"]["forbid_codex"])
        self.assertFalse(token_config["agenthub_backend"]["allow_codex_worker"])

    def test_explicit_empty_policy_can_allow_codex_in_token_saver(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            policy_file = Path(tmp) / "authority_policy.json"
            policy_file.write_text(json.dumps({
                "global_forbid_clients": [],
                "origin_forbid_clients": {},
            }), encoding="utf-8")
            project = _policy_project(tmp, clients={"codex": _codex()})
            with mock.patch.object(authorization, "POLICY_PATH", policy_file):
                result = authority.evaluate(
                    project=project, client="codex", entrypoint="token_saver",
                    role="implement", model="codex-local",
                    global_policy=None, runtime=_runtime(models=["codex-local"]))
        self.assertTrue(result["allowed"], result)
        self.assertEqual(result["code"], "ALLOW")


if __name__ == "__main__":
    unittest.main(verbosity=2)
