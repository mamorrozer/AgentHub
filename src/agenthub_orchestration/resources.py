"""Exact selection from a host-built A02 snapshot. No authorization or debit."""
from __future__ import annotations

from agenthub_model_router import resource_binding as rb

from .contracts import ContractValidationError, _is_carbon_identifier


def _identifier(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def resolve_binding(bindings: dict, target: dict, *, test_only: bool) -> dict:
    """Resolve a validated A01 target without choosing among ambiguous channels.

    The host supplies fresh build_bindings() output, never a task payload.
    A test binding proves discovery only. Real dispatch also requires A02's
    auto-execution and verification gates, independently of launch authority.
    """
    if (type(test_only) is not bool or not isinstance(bindings, dict)
            or bindings.get("schema") != rb.SCHEMA
            or not isinstance(bindings.get("bindings"), list)):
        raise ContractValidationError("BINDINGS_INVALID", "expected an A02 binding snapshot")
    if not isinstance(target, dict):
        raise ContractValidationError("TARGET_INVALID", "expected an A01 target")
    client, model, service = (target.get(k) for k in ("client_id", "model_id", "service_id"))
    if not (_identifier(client) and _identifier(model) and (service is None or _identifier(service))):
        raise ContractValidationError("TARGET_INVALID", "client and model identifiers required")

    matches = []
    for row in bindings["bindings"]:
        info = row.get("model_service") if isinstance(row, dict) else None
        if not isinstance(info, dict):
            raise ContractValidationError("BINDINGS_INVALID", "missing model service")
        if (info.get("client_id") == client and info.get("model_id") == model
                and (service is None or service == info.get("service_id"))):
            matches.append(row)
    if not matches:
        raise ContractValidationError("RESOURCE_NOT_FOUND", "no exact client/model/service binding")
    if len(matches) != 1:
        raise ContractValidationError("RESOURCE_AMBIGUOUS", "multiple matching services")

    row = matches[0]
    info = row["model_service"]
    runtime = row.get("agent_runtime")
    if (not isinstance(runtime, dict) or runtime.get("client_id") != client
            or not _identifier(info.get("service_id"))
            or row.get("binding_key") != info["service_id"]):
        raise ContractValidationError("RESOURCE_IDENTITY_MISMATCH", "invalid runtime or service identity")
    if any(_is_carbon_identifier(info.get(k))
           for k in ("model_id", "model_family", "service_id", "channel_id")):
        raise ContractValidationError("CARBON_AUTO_ROUTE_FORBIDDEN", "Carbon requires manual selection")

    levels = row.get("levels")
    for name in (("discoverable",) if test_only else rb.LEVELS):
        level = levels.get(name) if isinstance(levels, dict) else None
        if (not isinstance(level, dict) or level.get("state") != rb.YES
                or level.get("ok") is not True or level.get("reasons") != []
                or level.get("blocked_by_previous") is not False):
            raise ContractValidationError("RESOURCE_NOT_READY", f"binding requires {name}=YES")
    facts = row.get("dispatch_facts")
    required = ("available", "auto_executable", "verified", "evidenced", "quota_known", "budget_positive")
    if not test_only and (
        not isinstance(facts, dict) or any(facts.get(k) is not True for k in required)
        or not _identifier(runtime.get("adapter_id"))
        or runtime.get("adapter_enabled") is not True
        or runtime.get("adapter_real_mode") is not True
        or runtime.get("registry_availability") != "AVAILABLE"
        or info.get("execution_scope") != "HOST_BROKER_E2E"
        or info.get("auth_state") != ("NOT_REQUIRED" if info.get("channel_kind") == "LOCAL" else "VERIFIED")
        or info.get("quota_state") not in ("AVAILABLE", "UNLIMITED")
    ):
        raise ContractValidationError("RESOURCE_NOT_READY", "incomplete runtime, auth or quota facts")
    return row
