"""Synthetic owner policies for offline authorization and ledger tests."""
import json
from pathlib import Path


def owner_enable_codex(project):
    project = Path(project).resolve()
    policy_dir = project / ".agenthub_personal"
    policy_dir.mkdir(parents=True, exist_ok=True)
    policy = {
        "schema": "agenthub.external-workers.config/1",
        "projects": {project.name: {
            "project_id": str(project),
            "preferred_clients": ["codex", "local"],
            "codex": {
                "enabled": True,
                "subscription_status": "available",
                "auth_status": "LOGGED_IN",
                "billing_source": "synthetic-owner-test-policy",
                "verified": True,
                "installed": True,
                "executable": "codex-test-fixture",
                "default_model": "codex-local",
                "models": ["codex-local", "economy-model"],
                "capabilities": ["text", "code", "file_write", "run", "review"],
            },
            "local": {"enabled": True},
        }}}
    (policy_dir / "worker_policy.json").write_text(
        json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8")
    return project


def owner_enable_test_workers(project, clients):
    """Write an explicit, synthetic per-project opt-in for offline tests."""
    project = Path(project).resolve()
    policy_dir = project / ".agenthub_personal"
    policy_dir.mkdir(parents=True, exist_ok=True)
    blocks = {"local": {"enabled": True, "capabilities": [
        "text", "file_write", "run", "review", "deterministic"]}}
    fixture_models = {
        "antigravity-test-model", "gemini-4-hydrogen-medium", "gemini-4-neon-high",
        "gemini-4-neon-medium", "gemini-4-hydrogen-high", "claude-sonnet-5-5-medium",
        "economy-model", "codex-local", "doubao-test-model",
    }
    for client in clients:
        blocks[client] = {
            "enabled": True,
            "subscription_status": "available",
            "auth_status": "LOGGED_IN",
            "billing_source": "synthetic-owner-test-policy",
            "verified": True,
            "installed": True,
            "executable": client + "-test-fixture",
            "default_model": client + "-test-model",
            "models": sorted(fixture_models | {client + "-test-model"}),
            "capabilities": ["text", "code", "file_write", "run", "review", "plan"],
        }
    policy = {
        "schema": "agenthub.external-workers.config/1",
        "projects": {project.name: {"project_id": str(project), **blocks}},
    }
    (policy_dir / "worker_policy.json").write_text(
        json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8")
    return project
