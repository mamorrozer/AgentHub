"""Capability-driven execution-resource resolution for R17-E02.

The registry/catalogue snapshot answers *what exists*.  This module answers
*how it may be executed* without hardcoding a client name for every model:

* ``AGENT_RUNTIME`` - may edit project files through a host broker;
* ``MODEL_ONLY``    - may only return text / structured JSON;
* ``MANUAL_HANDOFF``- needs a human step, never launched by the router;
* ``LOCAL``         - deterministic host work, never consumes model quota.

Execution class comes from the adapter declaration (``execution_form``,
``supports_agent_file_edit``, ``manual_handoff``, ``handoff``).  A missing fact
stays unknown and fails closed; discovery never upgrades to execution.
"""
from __future__ import annotations

import copy

from agenthub_model_router import resource_binding as rb

from .contracts import ContractValidationError
from .resources import resolve_binding

AGENT_RUNTIME = "AGENT_RUNTIME"
MODEL_ONLY = "MODEL_ONLY"
MANUAL_HANDOFF = "MANUAL_HANDOFF"
LOCAL = "LOCAL"
EXECUTION_CLASSES = (AGENT_RUNTIME, MODEL_ONLY, MANUAL_HANDOFF, LOCAL)

_CLASS_RANK = {LOCAL: 0, MODEL_ONLY: 1, AGENT_RUNTIME: 2, MANUAL_HANDOFF: 3}


def _text(value) -> str:
    return str(value or "").strip()


def _upper(value) -> str:
    return _text(value).upper()


def execution_class(runtime: dict) -> str:
    """Classify one adapter declaration. No client-id switch."""
    runtime = runtime if isinstance(runtime, dict) else {}
    form = _text(runtime.get("execution_form")).lower()
    if form == "model_only":
        return MODEL_ONLY
    if form == "agent_runtime":
        return AGENT_RUNTIME
    if form in {"manual_handoff", "manual"}:
        return MANUAL_HANDOFF
    if runtime.get("supports_agent_file_edit") is False:
        return MODEL_ONLY
    handoff = _text(runtime.get("handoff"))
    status = _upper(runtime.get("adapter_real_status"))
    if runtime.get("manual_handoff") is True and not runtime.get("adapter_real_mode"):
        return MANUAL_HANDOFF
    if handoff and status in {"MANUAL_HANDOFF", "MANUAL_ONLY"}:
        return MANUAL_HANDOFF
    if _upper(runtime.get("adapter_kind")) in {"LOCAL", "LOCAL-DETERMINISTIC"}:
        return LOCAL
    return AGENT_RUNTIME


def _host_authorization(snapshot: dict) -> dict:
    value = snapshot.get("host_authorization") if isinstance(snapshot, dict) else None
    return value if isinstance(value, dict) else {}


def _cost_boundary(runtime: dict) -> dict:
    value = runtime.get("cost_boundary")
    out = copy.deepcopy(value) if isinstance(value, dict) else {}
    out.setdefault("required", False)
    out.setdefault("status", "NOT_REQUIRED" if out.get("required") is not True else "UNKNOWN")
    return out


def _binding_resource(row: dict) -> dict:
    info = row["model_service"]
    runtime = row["agent_runtime"]
    cls = execution_class(runtime)
    levels = row.get("levels") or {}
    return {
        "resource_id": row.get("binding_key"),
        "binding_key": row.get("binding_key"),
        "execution_class": cls,
        "execution_form": runtime.get("execution_form"),
        "client_id": info.get("client_id"),
        "service_id": info.get("service_id"),
        "model_id": info.get("model_id"),
        "channel_kind": info.get("channel_kind"),
        "adapter_id": runtime.get("adapter_id"),
        "adapter_kind": runtime.get("adapter_kind"),
        "supports_agent_file_edit": runtime.get("supports_agent_file_edit"),
        "manual_handoff": runtime.get("manual_handoff"),
        "model_binding": "BOUND",
        "readiness": {name: (levels.get(name) or {}).get("state", rb.UNKNOWN)
                      for name in rb.LEVELS},
        "selectable": (levels.get("selectable") or {}).get("state") == rb.YES,
        "executable": (levels.get("executable") or {}).get("state") == rb.YES,
        "execution_verified": (levels.get("execution_verified") or {}).get("state") == rb.YES,
        "reasons": list(row.get("reasons") or []),
        "cost_boundary": _cost_boundary(runtime),
    }


def _runtime_resources(snapshot: dict, bound_clients: set, bound_adapters: set) -> list:
    out = []
    adapters = snapshot.get("adapters") if isinstance(snapshot, dict) else None
    if not isinstance(adapters, dict):
        return out
    for key, adapter in sorted(adapters.items()):
        if not isinstance(adapter, dict):
            continue
        client_id = _text(adapter.get("client_id")) or _text(key)
        if client_id in bound_clients or key in bound_adapters \
                or _text(adapter.get("adapter_id")) in bound_adapters:
            continue
        runtime = {
            "adapter_kind": adapter.get("adapter_kind") or key,
            "execution_form": adapter.get("execution_form"),
            "supports_agent_file_edit": adapter.get("supports_agent_file_edit"),
            "manual_handoff": adapter.get("manual_handoff"),
            "handoff": adapter.get("handoff"),
            "adapter_real_mode": adapter.get("real_mode") is True,
            "adapter_real_status": adapter.get("real_status"),
            "cost_boundary": adapter.get("cost_boundary"),
        }
        cls = execution_class(runtime)
        out.append({
            "resource_id": key,
            "binding_key": None,
            "execution_class": cls,
            "execution_form": adapter.get("execution_form"),
            "client_id": client_id,
            "service_id": None,
            "model_id": None,
            "channel_kind": None,
            "adapter_id": key,
            "adapter_kind": adapter.get("adapter_kind") or key,
            "supports_agent_file_edit": adapter.get("supports_agent_file_edit"),
            "manual_handoff": adapter.get("manual_handoff"),
            "model_binding": "UNBOUND",
            "readiness": {name: rb.UNKNOWN for name in rb.LEVELS},
            "selectable": False,
            "executable": False,
            "execution_verified": False,
            "reasons": ["MODEL_UNBOUND"],
            "cost_boundary": _cost_boundary(runtime),
        })
    return out


def discover(snapshot: dict) -> dict:
    """Return every declared resource with its execution class and readiness."""
    if (not isinstance(snapshot, dict) or snapshot.get("schema") != rb.SCHEMA
            or not isinstance(snapshot.get("bindings"), list)):
        raise ContractValidationError("BINDINGS_INVALID", "expected an A02 binding snapshot")
    rows = [_binding_resource(row) for row in snapshot["bindings"]
            if isinstance(row, dict) and isinstance(row.get("model_service"), dict)]
    bound_clients = {row["client_id"] for row in rows}
    bound_adapters = {(row.get("adapter_id") or "") for row in rows}
    bound_adapters.discard("")
    rows.extend(_runtime_resources(snapshot, bound_clients, bound_adapters))
    # E06 describes candidate channels, never signed A02 execution bindings.
    classes = {"MODEL_SERVICE": MODEL_ONLY, "AGENT_RUNTIME": AGENT_RUNTIME,
               "HUMAN_HANDOFF": MANUAL_HANDOFF}
    for item in snapshot.get("domestic_catalog", ()):
        cls = classes[item["resource_class"]]
        rows.append(dict(resource_id=item["descriptor_id"], service_id=item["descriptor_id"],
                         client_id=item["client_id"], model_id=item["model_id"],
                         execution_class=cls, model_binding="DISCOVERY_ONLY",
                         supports_agent_file_edit=(cls == AGENT_RUNTIME and
                                                   item["capabilities"].get("file_edit") is True),
                         readiness={name: rb.UNKNOWN for name in rb.LEVELS},
                         selectable=False, executable=False, execution_verified=False,
                         reasons=["NOT_PROVEN"], cost_boundary={"status": "UNKNOWN"}))
    rows.sort(key=lambda item: (item["execution_class"], str(item["resource_id"])))
    counts = {name: 0 for name in EXECUTION_CLASSES}
    for row in rows:
        counts[row["execution_class"]] = counts.get(row["execution_class"], 0) + 1
    return {
        "schema": "agenthub.execution-resources/1",
        "resources": rows,
        "counts": counts,
        "public_defaults": "DISABLED_NOT_PROVEN",
    }


def select(snapshot: dict, *, execution_class=None, client_id=None,
           model_id=None, service_id=None, allow_auto=False) -> dict:
    """Select exactly one resource. Ambiguity is a refusal, never a guess."""
    wanted = _upper(execution_class) if execution_class else None
    if wanted is not None and wanted not in EXECUTION_CLASSES:
        raise ContractValidationError("INPUT_INVALID", "unknown execution_class")
    rows = discover(snapshot)["resources"]
    matches = []
    for row in rows:
        if row["model_binding"] != "BOUND":
            continue
        if wanted and row["execution_class"] != wanted:
            continue
        if client_id and row["client_id"] != client_id:
            continue
        if model_id and row["model_id"] != model_id:
            continue
        if service_id and row["service_id"] != service_id and row["binding_key"] != service_id:
            continue
        matches.append(row)
    if not matches:
        raise ContractValidationError("RESOURCE_NOT_FOUND", "no matching bound resource")
    if len(matches) > 1:
        if allow_auto and len({(row["client_id"], row["model_id"]) for row in matches}) == 1:
            matches = matches[:1]
        else:
            raise ContractValidationError(
                "RESOURCE_AMBIGUOUS",
                "multiple resources match; specify client_id/model_id/service_id")
    return matches[0]


def _target_from(resource: dict, target: dict | None) -> dict:
    target = dict(target or {})
    target.setdefault("client_id", resource["client_id"])
    target.setdefault("model_id", resource["model_id"])
    if resource.get("service_id") and not target.get("service_id"):
        target["service_id"] = resource["service_id"]
    return target


def resolve_execution_resource(snapshot: dict, target: dict, *, test_only: bool,
                               expected_artifacts=None,
                               host_authorization: dict | None = None) -> dict:
    """Resolve a target and enforce its execution-class boundary.

    The ordinary A02 ``resolve_binding`` gate runs first.  This function only
    adds the class contract; it never relaxes a binding level.
    """
    row = resolve_binding(snapshot, target, test_only=test_only)
    runtime = row["agent_runtime"]
    cls = execution_class(runtime)
    if cls == MANUAL_HANDOFF:
        raise ContractValidationError(
            "MANUAL_ONLY", "resource requires a human handoff and cannot be launched")

    adapter = runtime.get("adapter_config") or {}
    if (adapter.get("execution_form") and execution_class(adapter) != cls
            or cls == AGENT_RUNTIME and adapter.get("supports_agent_file_edit") is False):
        raise ContractValidationError("EXECUTION_CLASS_MISMATCH", "adapter capability conflict")
    outputs = list(expected_artifacts or [])
    if cls == MODEL_ONLY:
        if runtime.get("supports_agent_file_edit") is not False:
            raise ContractValidationError(
                "EXECUTION_CLASS_MISMATCH",
                "model-only resource does not declare supports_agent_file_edit=false")
        if outputs:
            raise ContractValidationError(
                "MODEL_ONLY_FILE_EDIT_FORBIDDEN",
                "model-only execution cannot promise project file artifacts")
        if not test_only:
            auth = host_authorization if isinstance(host_authorization, dict) else \
                _host_authorization(snapshot)
            if auth.get("model_only") is not True:
                raise ContractValidationError(
                    "PERMISSION_DENIED", "host did not authorize model-only execution")
    elif cls == AGENT_RUNTIME:
        if runtime.get("supports_agent_file_edit") is not True:
            raise ContractValidationError(
                "EXECUTION_CLASS_MISMATCH",
                "agent-runtime resource does not declare file-edit capability")
        if not test_only:
            auth = host_authorization if isinstance(host_authorization, dict) else \
                _host_authorization(snapshot)
            owner_preflight = runtime.get("owner_preflight") is True or \
                _upper(runtime.get("adapter_real_status")) == "VERIFIED_REAL_REQUEST"
            if not owner_preflight and auth.get("agent_runtime") is not True:
                raise ContractValidationError(
                    "PERMISSION_DENIED", "host did not authorize this agent runtime")
    elif cls == LOCAL:
        pass

    boundary = _cost_boundary(runtime)
    if not test_only and boundary.get("required") is True \
            and _upper(boundary.get("status")) != "VERIFIED":
        raise ContractValidationError(
            "RESOURCE_NOT_READY", "COST_BOUNDARY_UNKNOWN")

    out = copy.deepcopy(row)
    out["execution_class"] = cls
    out["execution_form"] = runtime.get("execution_form")
    out["supports_agent_file_edit"] = runtime.get("supports_agent_file_edit")
    out["adapter_kind"] = runtime.get("adapter_kind")
    out["cost_boundary"] = boundary
    out["host_authorization"] = copy.deepcopy(
        host_authorization if isinstance(host_authorization, dict)
        else _host_authorization(snapshot))
    return out


def resource_public(row: dict) -> dict:
    """Stable public view for the Leader discovery tool (no secrets, no config)."""
    return {
        "resource_id": row.get("resource_id"),
        "execution_class": row.get("execution_class"),
        "client_id": row.get("client_id"),
        "service_id": row.get("service_id"),
        "model_id": row.get("model_id"),
        "model_binding": row.get("model_binding"),
        "adapter_id": row.get("adapter_id"),
        "adapter_kind": row.get("adapter_kind"),
        "supports_agent_file_edit": row.get("supports_agent_file_edit"),
        "readiness": row.get("readiness"),
        "selectable": row.get("selectable"),
        "executable": row.get("executable"),
        "execution_verified": row.get("execution_verified"),
        "reasons": row.get("reasons"),
        "cost_boundary": row.get("cost_boundary"),
    }


__all__ = [
    "AGENT_RUNTIME",
    "EXECUTION_CLASSES",
    "LOCAL",
    "MANUAL_HANDOFF",
    "MODEL_ONLY",
    "discover",
    "execution_class",
    "resolve_execution_resource",
    "resource_public",
    "select",
]