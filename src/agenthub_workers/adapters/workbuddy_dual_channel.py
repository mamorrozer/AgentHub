# -*- coding: utf-8 -*-
"""WorkBuddy CN Dual-Channel registration, orchestration bridge & acceptance plan (R17-A10-R5).

Registers and binds the two WorkBuddy CN routes independently so AgentHub can
invoke them through a single unified contract without conflating them:

1. **Model-only (``workbuddy-cn-http``)** — local loopback HTTP OpenAI-compatible
   endpoint (``WorkBuddyHttpModelAdapter``) for pure text & structured JSON
   analysis. Never claims Agent file-editing capability.
2. **Agent Runtime (``workbuddy-cn``)** — official Headless CLI
   (``WorkBuddyHeadlessAdapter``) through the Host Launch Broker for file
   editing and engineering tasks.

Both routes remain ``enabled=False``, ``real_mode=False``, and
``real_status="NOT_PROVEN"`` by default, and fail closed with
``COST_BOUNDARY_UNKNOWN`` whenever a verifiable cost boundary is absent.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agenthub_model_router import catalog as catalog_mod
from agenthub_model_router import resource_binding as rb
from agenthub_orchestration.compat import from_worker_result_v1
from agenthub_orchestration.contracts import unknown_usage

from ..cost_boundary import (
    CHANNEL_AGENT_RUNTIME_CLI,
    CHANNEL_MODEL_ONLY_HTTP,
    resolve_cost_boundary,
)
from ..storage import utc_now

DUAL_CHANNEL_SCHEMA = "agenthub.workbuddy.dual-channel/1"
ACCEPTANCE_PLAN_SCHEMA = "agenthub.workbuddy.dual-channel-acceptance-plan/1"

MODEL_ONLY_CLIENT_ID = "workbuddy-cn-http"
AGENT_RUNTIME_CLIENT_ID = "workbuddy-cn"


def build_workbuddy_dual_channel_registration(
    *,
    http_model: str,
    cli_model: str,
    clients_doc: dict[str, Any] | None = None,
    quota_policy: dict[str, Any] | None = None,
    http_verified: bool = False,
    cli_verified: bool = False,
    http_auth_state: str = "UNVERIFIED",
    cli_auth_state: str = "UNVERIFIED",
    http_quota_state: str = "UNKNOWN",
    cli_quota_state: str = "UNKNOWN",
    http_availability: str = "MANUAL_REQUIRED",
    cli_availability: str = "MANUAL_REQUIRED",
) -> dict[str, Any]:
    """Build independent Model Service & Agent Runtime registrations and A02 bindings.

    Pure and read-only: no network call, no process launch, no credential read.
    """
    http_model_id = str(http_model or "").strip()
    cli_model_id = str(cli_model or "").strip()
    if not http_model_id or http_model_id.upper() == "UNKNOWN":
        raise ValueError("http_model must be a concrete model id")
    if not cli_model_id or cli_model_id.upper() == "UNKNOWN":
        raise ValueError("cli_model must be a concrete model id")

    http_service = catalog_mod.normalize(
        {
            "channel_id": MODEL_ONLY_CLIENT_ID,
            "model_id": http_model_id,
            "client_id": MODEL_ONLY_CLIENT_ID,
            "execution_agent": MODEL_ONLY_CLIENT_ID,
            "channel_kind": "DIRECT_API",
            "region": "CN",
            "display_name": f"{MODEL_ONLY_CLIENT_ID}/{http_model_id}",
            "capabilities": ["text", "json"],
            "auth": {"state": http_auth_state},
            "quota": {
                "source": "UNKNOWN",
                "sharing": "UNKNOWN",
                "state": http_quota_state,
                "remaining": None,
                "unit": "UNKNOWN",
            },
            "price": {"model": "UNKNOWN", "verified": False},
            "execution": {
                "verified": bool(http_verified),
                "auto_executable": bool(http_verified),
                "scope": "HOST_BROKER_E2E" if http_verified else "NOT_RUN",
                "evidence": [],
            },
            "availability": http_availability,
        },
        source="workbuddy_dual_channel",
    )

    cli_service = catalog_mod.normalize(
        {
            "channel_id": AGENT_RUNTIME_CLIENT_ID,
            "model_id": cli_model_id,
            "client_id": AGENT_RUNTIME_CLIENT_ID,
            "execution_agent": AGENT_RUNTIME_CLIENT_ID,
            "channel_kind": "CLI",
            "region": "CN",
            "display_name": f"{AGENT_RUNTIME_CLIENT_ID}/{cli_model_id}",
            "capabilities": ["text", "code", "review"],
            "auth": {"state": cli_auth_state},
            "quota": {
                "source": "UNKNOWN",
                "sharing": "UNKNOWN",
                "state": cli_quota_state,
                "remaining": None,
                "unit": "UNKNOWN",
            },
            "price": {"model": "UNKNOWN", "verified": False},
            "execution": {
                "verified": bool(cli_verified),
                "auto_executable": bool(cli_verified),
                "scope": "HOST_BROKER_E2E" if cli_verified else "NOT_RUN",
                "evidence": [],
            },
            "availability": cli_availability,
        },
        source="workbuddy_dual_channel",
    )

    registry_records = [
        {
            "client_id": MODEL_ONLY_CLIENT_ID,
            "plane": "code_execution",
            "execution_form": "model_only",
            "supports_agent_file_edit": False,
            "availability": http_availability,
            "verified": {"execute": bool(http_verified)},
        },
        {
            "client_id": AGENT_RUNTIME_CLIENT_ID,
            "plane": "code_execution",
            "execution_form": "agent_runtime",
            "supports_agent_file_edit": True,
            "availability": cli_availability,
            "verified": {"execute": bool(cli_verified), "acp_handshake": False},
        },
    ]

    catalog_doc = catalog_mod.load(services=[http_service, cli_service])
    bindings = rb.build_bindings(
        catalog=catalog_doc,
        registry={"clients": registry_records},
        clients=clients_doc or {},
        quota_policy=quota_policy or {},
    )

    return {
        "schema": DUAL_CHANNEL_SCHEMA,
        "generated_at": utc_now(),
        "routes": {
            "model_only": {
                "client_id": MODEL_ONLY_CLIENT_ID,
                "adapter_kind": "workbuddy-http",
                "service_id": http_service["service_id"],
                "channel_id": http_service["channel_id"],
                "model_id": http_model_id,
                "execution_form": "model_only",
                "supports_agent_file_edit": False,
            },
            "agent_runtime": {
                "client_id": AGENT_RUNTIME_CLIENT_ID,
                "adapter_kind": "workbuddy-headless",
                "service_id": cli_service["service_id"],
                "channel_id": cli_service["channel_id"],
                "model_id": cli_model_id,
                "execution_form": "agent_runtime",
                "supports_agent_file_edit": True,
            },
        },
        "catalog": catalog_doc,
        "registry": {"clients": registry_records},
        "bindings": bindings,
    }


def worker_result_to_orchestration_result(
    envelope: dict[str, Any],
    *,
    layer: str = "LIGHTWEIGHT_INVOKE",
    evidence_ref: str | None = None,
) -> dict[str, Any]:
    """Project a WorkBuddy worker-result/1 envelope into agenthub.agent-result/1.

    Honest usage mapping: converts measured token counts only when at least one
    non-negative integer token field is present and an ``evidence_ref`` exists;
    otherwise emits ``unknown_usage()`` (never fills 0).
    """
    data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
    http_obs = data.get("http_observation") if isinstance(data.get("http_observation"), dict) else {}
    client_report = data.get("client_report") if isinstance(data.get("client_report"), dict) else {}
    raw_usage = http_obs.get("usage") or client_report.get("usage")

    usage_block = unknown_usage()
    if isinstance(raw_usage, dict):
        in_tok = raw_usage.get("input_tokens", raw_usage.get("prompt_tokens"))
        out_tok = raw_usage.get("output_tokens", raw_usage.get("completion_tokens"))
        tot_tok = raw_usage.get("total_tokens")
        has_measured = any(
            isinstance(v, int) and not isinstance(v, bool) and v >= 0
            for v in (in_tok, out_tok, tot_tok)
        )
        ref = evidence_ref or (
            "outputs/client_report.json" if envelope.get("status") == "RESULT_READY" else "state.json"
        )
        if has_measured:
            raw_cost = http_obs.get("cost_usd", client_report.get("total_cost_usd"))
            cost_val = (
                float(raw_cost)
                if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool) and raw_cost >= 0
                else None
            )
            usage_block = {
                "state": "MEASURED",
                "input_tokens": in_tok if isinstance(in_tok, int) and not isinstance(in_tok, bool) else None,
                "output_tokens": out_tok if isinstance(out_tok, int) and not isinstance(out_tok, bool) else None,
                "total_tokens": tot_tok if isinstance(tot_tok, int) and not isinstance(tot_tok, bool) else None,
                "cost_usd": cost_val,
                "currency": "USD" if cost_val is not None else None,
                "evidence_ref": ref,
            }

    return from_worker_result_v1(envelope, layer=layer, usage=usage_block)


def build_next_real_acceptance_plan(
    *,
    http_endpoint: str = "http://127.0.0.1:8790",
    http_model: str = "hy4flash",
    cli_model: str = "hy4flash",
    data_root: Path | str | None = None,
    http_approval_id: str | None = None,
    cli_approval_id: str | None = None,
    http_claim: dict[str, Any] | None = None,
    cli_claim: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the fail-closed next real acceptance plan for both WorkBuddy routes.

    The plan reports ``BLOCKED`` with ``COST_BOUNDARY_UNKNOWN`` unless the
    explicit data root holds a signed authority approval for *that* channel.
    Route-scoped approvals mean a Model-only approval never unblocks the Agent
    Runtime route and vice versa.  Never executes any request.
    """
    http_decision = resolve_cost_boundary(
        data_root=data_root,
        channel=CHANNEL_MODEL_ONLY_HTTP,
        claim=http_claim if http_claim is not None else (
            {"approval_id": http_approval_id} if http_approval_id else None
        ),
        client_id=MODEL_ONLY_CLIENT_ID,
        model=http_model,
    )
    cli_decision = resolve_cost_boundary(
        data_root=data_root,
        channel=CHANNEL_AGENT_RUNTIME_CLI,
        claim=cli_claim if cli_claim is not None else (
            {"approval_id": cli_approval_id} if cli_approval_id else None
        ),
        client_id=AGENT_RUNTIME_CLIENT_ID,
        model=cli_model,
    )

    def _blockers(decision: dict[str, Any]) -> list[str]:
        if decision.get("ok") is True:
            return []
        out = ["COST_BOUNDARY_UNKNOWN"]
        code = str(decision.get("code") or "COST_BOUNDARY_UNKNOWN")
        if code != "COST_BOUNDARY_UNKNOWN":
            out.append(code)
        return out

    http_blockers = _blockers(http_decision)
    cli_blockers = _blockers(cli_decision)

    overall_status = "READY_FOR_OWNER_EXECUTION" if (not http_blockers and not cli_blockers) else "BLOCKED"
    overall_reason = "OK" if overall_status == "READY_FOR_OWNER_EXECUTION" else "COST_BOUNDARY_UNKNOWN"

    def _summary(decision: dict[str, Any]) -> dict[str, Any]:
        return {
            "verified": decision.get("ok") is True,
            "mode": decision.get("mode", "UNKNOWN"),
            "code": decision.get("code"),
            "approval_id": decision.get("approval_id"),
            "approved_by": decision.get("approved_by"),
            "expires_at": decision.get("expires_at"),
            "server_side_cap_verified": bool(decision.get("server_side_cap_verified")),
            "server_side_cap": decision.get("server_side_cap"),
            "owner_accepted_unbounded_risk": bool(decision.get("owner_accepted_unbounded_risk")),
            "max_requests": decision.get("max_requests"),
            "max_cost_usd": decision.get("max_cost_usd"),
            "provider_metering": "UNKNOWN",
            "zero_cost_assumed": False,
        }

    return {
        "schema": ACCEPTANCE_PLAN_SCHEMA,
        "generated_at": utc_now(),
        "status": overall_status,
        "reason_code": overall_reason,
        "real_generation_executed": False,
        "auto_retry_allowed": False,
        "default_enabled": False,
        "zero_cost_assumed": False,
        "cost_boundary_source": "SIGNED_AUTHORITY_APPROVAL_UNDER_DATA_ROOT",
        "routes": {
            "model_only_http": {
                "client_id": MODEL_ONLY_CLIENT_ID,
                "adapter_kind": "workbuddy-http",
                "endpoint": http_endpoint,
                "model": http_model,
                "status": "READY" if not http_blockers else "BLOCKED",
                "blockers": http_blockers,
                "cost_boundary": _summary(http_decision),
                "constraints": {
                    "loopback_only": True,
                    "allow_redirects": False,
                    "use_env_proxy": False,
                    "connect_timeout_seconds": 5,
                    "read_timeout_seconds": 60,
                    "max_tokens": 64,
                    "max_launches": 1,
                    "retry": "FORBIDDEN",
                    "structured_json_schema": True,
                    "unlocks_agent_runtime": False,
                },
                "pre_cleanup_evidence": "Persist capture_redacted_evidence_bundle() outside temp dir before cleanup.",
            },
            "agent_runtime_cli": {
                "client_id": AGENT_RUNTIME_CLIENT_ID,
                "adapter_kind": "workbuddy-headless",
                "model": cli_model,
                "status": "READY" if not cli_blockers else "BLOCKED",
                "blockers": cli_blockers,
                "cost_boundary": _summary(cli_decision),
                "constraints": {
                    "isolated_signed_sandbox": True,
                    "one_time_lease_and_budget_revocation": True,
                    "permission_mode": "default",
                    "max_launches": 1,
                    "max_turns": 1,
                    "strict_mcp_config": True,
                    "no_session_persistence": True,
                    "retry": "FORBIDDEN",
                    "paid_fallback": False,
                    "timeout_seconds": 60,
                },
                "pre_cleanup_evidence": "Persist capture_redacted_evidence_bundle() (exit_code, timed_out, stream lengths, event sequence, redacted stderr, host-journal summary) outside temp dir before cleanup.",
            },
        },
    }


__all__ = [
    "ACCEPTANCE_PLAN_SCHEMA",
    "AGENT_RUNTIME_CLIENT_ID",
    "DUAL_CHANNEL_SCHEMA",
    "MODEL_ONLY_CLIENT_ID",
    "build_next_real_acceptance_plan",
    "build_workbuddy_dual_channel_registration",
    "worker_result_to_orchestration_result",
]
