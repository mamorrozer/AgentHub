"""R17-E02 test-only MCP host.

Synthetic WorkBuddy CN routes, synthetic model ids, loopback HTTP only.  The
real product defaults stay disabled/NOT_PROVEN; this host exists solely so the
stdio MCP protocol can be exercised without a provider call.
"""
from __future__ import annotations

import copy
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (
    str(ROOT),
    str(ROOT / "src"),
    str(ROOT / "adapters" / "client_integration" / "src"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from agenthub_model_router import catalog as catalog_mod
from agenthub_model_router import resource_binding
from agenthub_orchestration import mcp_runtime
from agenthub_workers.adapters.workbuddy_dual_channel import (
    build_workbuddy_dual_channel_registration,
)
from agenthub_workers.model_only_runtime import WorkBuddyHttpModelOnlyPort


def _snapshot(project: Path, http_port: int) -> dict:
    inputs = resource_binding.load_inputs()
    public_catalog = inputs["catalog"]
    adapters = copy.deepcopy(inputs["clients"]["clients"])
    quota = copy.deepcopy(inputs["quota_policy"])

    cn = adapters.setdefault("workbuddy-cn", {})
    cn.update({
        "client_id": "workbuddy-cn", "enabled": True, "real_mode": False,
        "test_only": True, "preflight_approved": True,
        "real_status": "TEST_ONLY_VERIFIED", "status_reason": "SYNTHETIC_ONLY",
        "model": "client-default", "execution_form": "agent_runtime",
        "supports_agent_file_edit": True, "owner_preflight": False,
        "authorization_mode": "host_authorization",
        "cost_boundary": {"required": True, "status": "UNKNOWN",
                          "channel": "AGENT_RUNTIME_CLI"},
    })
    http = adapters.setdefault("workbuddy-cn-http", {})
    http.update({
        "client_id": "workbuddy-cn-http", "enabled": True, "real_mode": False,
        "test_only": True, "preflight_approved": True,
        "real_status": "TEST_ONLY_VERIFIED", "status_reason": "SYNTHETIC_ONLY",
        "model": "client-default", "execution_form": "model_only",
        "supports_agent_file_edit": False, "owner_preflight": False,
        "authorization_mode": "host_authorization",
        "endpoint": "http://127.0.0.1:%d" % http_port,
        "cost_boundary": {"required": True, "status": "UNKNOWN",
                          "channel": "MODEL_ONLY_HTTP"},
    })

    dual = build_workbuddy_dual_channel_registration(
        http_model="client-default", cli_model="client-default",
        clients_doc={"clients": adapters}, quota_policy=quota,
        http_verified=False, cli_verified=False,
        http_auth_state="VERIFIED", cli_auth_state="VERIFIED",
        http_quota_state="KNOWN", cli_quota_state="KNOWN",
        http_availability="AVAILABLE", cli_availability="AVAILABLE",
    )
    quota = copy.deepcopy(quota)
    quota.setdefault("model_catalog", {})["workbuddy-cn"] = ["client-default"]
    quota.setdefault("model_catalog", {})["workbuddy-cn-http"] = ["client-default"]
    quota.setdefault("budgets", {})["workbuddy-cn"] = {"execute": 5, "plan": 5, "review": 5}
    quota.setdefault("budgets", {})["workbuddy-cn-http"] = {"execute": 5, "plan": 5, "review": 5}

    registry = {"clients": [
        {"client_id": "workbuddy-cn", "plane": "code_execution",
         "execution_form": "agent_runtime", "supports_agent_file_edit": True,
         "availability": "AVAILABLE", "verified": {"execute": False}},
        {"client_id": "workbuddy-cn-http", "plane": "code_execution",
         "execution_form": "model_only", "supports_agent_file_edit": False,
         "availability": "AVAILABLE", "verified": {"execute": False}},
        {"client_id": "deepseek", "plane": "code_execution",
         "execution_form": "agent_runtime", "supports_agent_file_edit": True,
         "availability": "BLOCKED", "verified": {"execute": False}},
        {"client_id": "doubao", "plane": "code_execution",
         "execution_form": "agent_runtime", "supports_agent_file_edit": True,
         "availability": "AVAILABLE", "verified": {"execute": True}},
    ]}
    services = list(public_catalog["services"]) + list(dual["catalog"]["services"])
    combined = catalog_mod.load(services=services)
    snapshot = resource_binding.build_bindings(
        catalog=combined, registry=registry, clients={"clients": adapters},
        quota_policy=quota)
    snapshot["host_authorization"] = {
        "agent_runtime": True, "model_only": True, "local": True}
    snapshot["synthetic"] = {
        "schema": "agenthub.e02.synthetic/1", "project": str(project),
        "http_port": http_port, "provider_calls": 0,
    }
    return snapshot


def main() -> int:
    project = Path(os.environ["E02_PROJECT"]).resolve()
    http_port = int(os.environ["E02_HTTP_PORT"])
    snapshot = _snapshot(project, http_port)

    def bindings():
        return snapshot

    def test_only(provider):
        return provider in {"workbuddy-cn", "workbuddy-cn-http"}

    def model_only_port(proj, resource):
        cfg = dict(((resource or {}).get("agent_runtime") or {}).get("adapter_config") or {})
        cfg["endpoint"] = "http://127.0.0.1:%d" % http_port
        return WorkBuddyHttpModelOnlyPort(proj, adapter_config=cfg)

    mcp_runtime.host_bindings = bindings
    mcp_runtime.host_test_only = test_only
    mcp_runtime.host_authorization = lambda: {
        "agent_runtime": True, "model_only": True, "local": True}
    mcp_runtime.host_model_only_port = model_only_port

    from agenthub_workers import agenthub_mcp
    return agenthub_mcp.main()


if __name__ == "__main__":
    raise SystemExit(main())