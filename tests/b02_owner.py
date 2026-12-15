"""Trusted synthetic A02 snapshot and complete L01 receipts for legacy MCP tests."""
from unittest.mock import patch

from agenthub_model_router import resource_binding
from tests import test_r17_resource_binding as fixtures


def owner_snapshot():
    client = "antigravity-cli"
    models = ["gemini-4-hydrogen-medium", "gemini-4-neon-medium", "claude-sonnet-5-5-medium"]
    clients = fixtures._verified_clients()
    clients["clients"][client].update(enabled=True, real_mode=True, real_preflight_approved=True,
                                      real_status="VERIFIED_REAL_REQUEST")
    quota = fixtures._verified_quota_policy()
    quota["model_catalog"][client] = models
    quota["budgets"][client]["execute"] = 10
    matrix = fixtures._registry_matrix()
    row = next(r for r in matrix["clients"] if r["client_id"] == "codex")
    row.update(client_id=client, availability="AVAILABLE")
    matrix["clients"] = [row]
    bindings = []
    for model in models:
        clients["clients"][client]["model"] = model
        service = fixtures._verified_service(client_id=client, execution_agent=client,
                                             channel_id=client, model_id=model)
        snapshot = resource_binding.build_bindings(
            catalog=[service], registry=matrix, clients=clients, quota_policy=quota, now=fixtures.NOW)
        bindings.extend(snapshot["bindings"])
    return dict(schema=resource_binding.SCHEMA, bindings=bindings)


def bind_owner():
    return patch("agenthub_orchestration.mcp_runtime.host_bindings", side_effect=owner_snapshot)


def receipt_fields(req):
    from l01 import registry

    return dict(schema="agenthub.worker-result/1", client_id=registry.spec(req["client_id"]).client_id,
                requested_model=req["model"], launch_started=True, test_only=False,
                **{key: req[key] for key in ("task_id", "run_id", "plan_id", "step_id", "attempt_id")})
