"""Test-only host fixtures. The MCP transport, router, L01 and Worker are real."""
import os
from pathlib import Path
from unittest.mock import patch


def serve():
    root = Path(os.environ["AGENTHUB_TEST_DATA_ROOT"])
    if os.environ.get("AGENTHUB_DATA_ROOT_MODE") != "test" or not root.is_dir():
        raise RuntimeError("isolated test root required")

    from agenthub_orchestration import mcp_runtime
    from agenthub_workers import agenthub_mcp as mcp
    from tests.test_r17_b01_resources import sample_bindings
    from tests.test_v05_provider_integration import ProviderIntegrationTests

    def inspect(project, provider, key, model, **kwargs):
        allowed = (project == Path(os.environ["B02_PROJECT"]) and provider == "codex"
                   and model == "gpt-6.1-sol")
        return dict(authorized=allowed, auth_source="trust_root", auth_tier=1,
                    reason_code="OK" if allowed else "PERMISSION_DENIED",
                    blockers=[] if allowed else ["PERMISSION_DENIED"],
                    policy_ok=allowed, worker_ok=True, prerequisites_ok=True,
                    lease_ok=False, budget_ok=True, owner_action_command=None,
                    budget={"remaining": 2}, daily_budget={"remaining": 2})

    def route(*, provider, model, **kwargs):
        return dict(blocked=False, provider=provider, client_key="codex", model=model,
                    model_router={"selection_source": "explicit"})

    with (patch.object(mcp.model_routing, "resolve_provider_and_model", side_effect=route),
          patch.object(mcp.trust_policy, "match_trust_root", return_value=({"root_id": "test"}, None)),
          ProviderIntegrationTests()._auth_ok_patch(),
          patch("agenthub_workers.provider_config.get_provider_override", return_value={}),
          patch.object(mcp_runtime, "host_test_only", return_value=True),
          patch.object(mcp_runtime, "host_bindings",
                       return_value=sample_bindings("codex", "gpt-6.1-sol")),
          patch.object(mcp.provider_cli, "inspect_project_authorization", side_effect=inspect)):
        if os.environ.get("B02_LOST_ACK") == "1":
            from l01 import bridge
            execute = bridge.execute_step

            def lose_ack(*args, **kwargs):
                execute(*args, **kwargs)
                raise OSError("synthetic acknowledgement lost")

            with patch.object(bridge, "execute_step", side_effect=lose_ack):
                return mcp.main()
        return mcp.main()


if __name__ == "__main__":
    raise SystemExit(serve())
