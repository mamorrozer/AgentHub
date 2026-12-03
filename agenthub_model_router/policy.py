# -*- coding: utf-8 -*-
"""Router policy: defaults, project opt-in, provenance.

Resolution order (later wins per key):

1. safe defaults in this file;
2. ``config/routing_policy.json`` shipped with the module;
3. ``<project>/.agenthub_personal/model_router.json`` (owner opt-in/override);
4. a workflow ``model_router`` block.

The automatic gate is **closed** unless a project or workflow says
``enabled: true``.  Preview and the panel work regardless: an owner must be
able to see *why* nothing is eligible before turning anything on.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

SCHEMA = "agenthub.model_router.policy/1"

DEFAULT_POLICY = {
    "schema": SCHEMA,
    "version": "1.0.0",
    "enabled": False,
    "mode": "free_first",
    "defaults": {
        "prefer_local": True,
        "deterministic_local_only": True,
        "allow_subscribed_auto": False,
        "allow_payg_auto": False,
        "allow_unknown_price_auto": False,
        "allow_unknown_quota_auto": False,
        "allow_promo_expired_auto": False,
        "execution_verified_required": True,
        "allow_explicit_unknowns": True,
        "require_confirmation_for_explicit_unknowns": True,
        "auto_switch_on_insufficient_budget": False,
        "auto_retry_on_block": False,
        "require_money_price_for_payg": True,
    },
    "complexity": {
        "modules_gte": 2,
        "independent_tracks_gte": 2,
        "dependency_depth_gte": 3,
        "risk": ["high", "critical"],
        "needs_review": True,
    },
    "capabilities": {
        "local": [],
        "simple": ["text"],
        "complex": ["text", "code"],
        "review": ["text", "code", "review"],
        "ui": ["text", "code"],
    },
    "limits": {
        "max_launches_per_task": 2,
        "max_launches_per_service_per_task": 1,
        "max_project_launches_per_hour": 20,
        "hard_cap_per_request": 4,
        "no_auto_retry": True,
        "reuse_session": True,
    },
    "pool": {
        "treat_unknown_sharing_as_independent": False,
        "same_pool_remaining_is_additive": False,
    },
    "budget": {
        "currency": "CNY",
        "period": "project",
        "require_known_spent_for_paid_auto": True,
        "allow_estimate_as_spent": True,
    },
    "selection": {
        "cost_order": ["FREE", "SUBSCRIBED", "PAYG", "UNKNOWN"],
        "tie_break": ["capability_fit", "latency", "service_id"],
        "explicit_only_clients": ["codex"],
        "explicit_only_channels": [],
    },
    "integration": {
        "respect_step_explicit_model": True,
        "attach_preview_to_recommendation": True,
        "override_only_when_enabled": True,
        "allowed_auto_agents": ["local", "doubao", "antigravity"],
    },
}


class PolicyError(ValueError):
    pass


def module_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _read(path: Path) -> dict:
    try:
        body = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return body if isinstance(body, dict) else {}


def _merge(base: dict, overlay: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (overlay or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _validate(policy: dict, sources) -> dict:
    if str(policy.get("schema") or "") != SCHEMA:
        raise PolicyError("model_router policy schema must be %r (sources: %s)"
                          % (SCHEMA, ", ".join(sources)))
    defaults = policy.get("defaults") or {}
    for key in ("prefer_local", "deterministic_local_only", "allow_subscribed_auto",
                "allow_payg_auto", "allow_unknown_price_auto",
                "allow_unknown_quota_auto", "allow_promo_expired_auto",
                "execution_verified_required", "allow_explicit_unknowns",
                "require_confirmation_for_explicit_unknowns",
                "auto_switch_on_insufficient_budget", "auto_retry_on_block"):
        if not isinstance(defaults.get(key), bool):
            raise PolicyError("defaults.%s must be a boolean" % key)
    limits = policy.get("limits") or {}
    for key in ("max_launches_per_task", "max_launches_per_service_per_task",
                "max_project_launches_per_hour", "hard_cap_per_request"):
        if not isinstance(limits.get(key), int) or limits[key] < 1:
            raise PolicyError("limits.%s must be a positive integer" % key)
    if bool(limits.get("no_auto_retry")) is not True:
        raise PolicyError("limits.no_auto_retry must stay true: this router "
                          "never retries a blocked or failed service")
    order = (policy.get("selection") or {}).get("cost_order")
    if not isinstance(order, list) or list(order) != ["FREE", "SUBSCRIBED",
                                                      "PAYG", "UNKNOWN"]:
        raise PolicyError("selection.cost_order must keep FREE first and "
                          "UNKNOWN last")
    if "codex" not in ((policy.get("selection") or {}).get(
            "explicit_only_clients") or []):
        raise PolicyError("Codex must remain explicit-only")
    return policy


def load(project=None, *, workflow=None, root=None) -> dict:
    base = Path(root).resolve() if root else module_root()
    sources = ["defaults"]
    policy = copy.deepcopy(DEFAULT_POLICY)

    shipped = base / "config" / "routing_policy.json"
    if shipped.is_file():
        policy = _merge(policy, _read(shipped))
        sources.append(str(shipped))

    project_dir = Path(project).resolve() if project else None
    opt_in = False
    if project_dir:
        path = project_dir / ".agenthub_personal" / "model_router.json"
        if path.is_file():
            doc = _read(path)
            overlay = dict(doc)
            overlay.pop("schema", None)
            policy = _merge(policy, overlay)
            sources.append(str(path))
            opt_in = True

    block = (workflow or {}).get("model_router")
    if isinstance(block, dict) and block:
        overlay = dict(block)
        overlay.pop("schema", None)
        policy = _merge(policy, overlay)
        sources.append("workflow:model_router")
        opt_in = True

    policy = _validate(policy, sources)
    policy["_sources"] = sources
    policy["_project"] = str(project_dir) if project_dir else None
    policy["_opt_in"] = opt_in
    return policy


def is_enabled(policy: dict) -> bool:
    return bool((policy or {}).get("enabled")) and bool((policy or {}).get("_opt_in"))


def describe(policy: dict) -> dict:
    defaults = (policy or {}).get("defaults") or {}
    return {
        "schema": SCHEMA,
        "version": policy.get("version"),
        "active": is_enabled(policy),
        "opt_in": bool(policy.get("_opt_in")),
        "mode": policy.get("mode"),
        "sources": policy.get("_sources"),
        "cost_order": ((policy.get("selection") or {}).get("cost_order")),
        "explicit_only_clients": ((policy.get("selection") or {}).get(
            "explicit_only_clients")),
        "switches": {key: defaults.get(key) for key in (
            "prefer_local", "deterministic_local_only", "allow_subscribed_auto",
            "allow_payg_auto", "allow_unknown_price_auto",
            "allow_unknown_quota_auto", "auto_switch_on_insufficient_budget",
            "auto_retry_on_block")},
        "limits": policy.get("limits"),
        "pool": policy.get("pool"),
        "budget": policy.get("budget"),
    }
