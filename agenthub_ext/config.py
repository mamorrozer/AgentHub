"""Project-level policy: when a client may run, and which client a task routes to.

The baseline (V1.3) disabled Codex in code (``CODEX_DISABLED``).  TASK46 moves
that decision to data: a project either enables Codex or it does not, and the
policy layer is the only place that knows about subscriptions.  Switching away
from Codex when its subscription is unavailable therefore needs no code change.
"""
from __future__ import annotations

import json
from pathlib import Path

from .paths import config_dir

SCHEMA = "agenthub.external-workers.config/1"
CODE_CLIENTS = ("codex", "workbuddy", "doubao")
DEFAULT_FALLBACK = ("workbuddy", "doubao")


class ConfigError(ValueError):
    pass


def config_path(path=None) -> Path:
    if path:
        return Path(path).resolve()
    return config_dir() / "projects.json"


def load(path=None) -> dict:
    document = json.loads(config_path(path).read_text(encoding="utf-8"))
    if document.get("schema") != SCHEMA:
        raise ConfigError("unexpected config schema: %r" % document.get("schema"))
    projects = document.get("projects")
    if not isinstance(projects, dict) or not projects:
        raise ConfigError("config must declare at least one project")
    return document


def project_block(document: dict, project: str) -> dict:
    projects = document.get("projects") or {}
    if project in projects:
        return dict(projects[project])
    if document.get("default_project"):
        return dict(projects[document["default_project"]])
    raise ConfigError("unknown project: %s" % project)


def _merged_client(document: dict, project: str, client: str) -> dict:
    defaults = dict((document.get("defaults") or {}).get(client) or {})
    overrides = dict((project_block(document, project).get(client)) or {})
    merged = dict(defaults)
    merged.update(overrides)
    merged["project_id"] = project_block(document, project).get("project_id") or project
    return merged


def codex_gate(document: dict, project: str, *, registry: dict | None = None) -> dict:
    """Decide whether Codex may execute for this project.

    ``subscription_status`` values:
      available   -> eligible (subject to binary/auth verification)
      unavailable -> not eligible; fall back per ``fallback_order``
      unknown     -> not eligible until the project says available
    """
    client = _merged_client(document, project, "codex")
    enabled = client.get("enabled") is True
    subscription = str(client.get("subscription_status") or "unknown").lower()
    reasons = []
    eligible = True
    if not enabled:
        eligible = False
        reasons.append("PROJECT_DISABLED_CODEX")
    if subscription == "unavailable":
        eligible = False
        reasons.append("CODEX_SUBSCRIPTION_UNAVAILABLE")
    elif subscription != "available":
        eligible = False
        reasons.append("CODEX_SUBSCRIPTION_UNKNOWN")
    if registry is not None:
        codex = (registry.get("clients") or {}).get("codex") or {}
        if codex and codex.get("available") is not True:
            eligible = False
            reasons.append(codex.get("blocker") or "CODEX_CLIENT_NOT_AVAILABLE")
    return {
        "client": "codex",
        "enabled": enabled,
        "subscription_status": subscription,
        "eligible": eligible,
        "reasons": reasons,
        "config": client,
    }


def resolve(document: dict, project: str, *, registry: dict | None = None,
            capability: str = "code_execution") -> dict:
    """Return the ordered routing decision for one capability.

    Order is: project ``preferred_clients`` filtered by eligibility, then
    ``fallback_order``.  The decision is data only; execution still goes
    through the eight-operation worker contract.
    """
    block = project_block(document, project)
    preferred = list(block.get("preferred_clients") or [])
    fallback = list((document.get("defaults") or {}).get("fallback_order") or DEFAULT_FALLBACK)

    candidates = []
    seen = set()
    for client in preferred + fallback:
        if client in seen or client not in CODE_CLIENTS:
            continue
        seen.add(client)
        if client == "codex":
            gate = codex_gate(document, project, registry=registry)
            candidates.append({
                "client": "codex",
                "eligible": gate["eligible"],
                "reasons": gate["reasons"] or ["OK"],
                "subscription_status": gate["subscription_status"],
            })
            continue
        client_cfg = _merged_client(document, project, client)
        eligible = client_cfg.get("enabled") is True
        reasons = ["OK"] if eligible else ["PROJECT_DISABLED_%s" % client.upper()]
        if registry is not None:
            entry = (registry.get("clients") or {}).get(client) or {}
            if entry and entry.get("available") is not True:
                eligible = False
                reasons = [entry.get("blocker") or "%s_NOT_AVAILABLE" % client.upper()]
        candidates.append({
            "client": client,
            "eligible": eligible,
            "reasons": reasons,
            "subscription_status": client_cfg.get("subscription_status") or "n/a",
        })

    selected = next((c["client"] for c in candidates if c["eligible"]), None)
    return {
        "schema": "agenthub.external-workers.policy-decision/1",
        "project": project,
        "capability": capability,
        "selected": selected,
        "candidates": candidates,
        "blocked": selected is None,
    }


def adapter_config(document: dict, project: str, client: str, discovery: dict,
                   *, model: str | None = None, timeout_seconds: int | None = None) -> dict:
    """Build the config dict consumed by the baseline worker adapters."""
    cfg = _merged_client(document, project, client)
    entry = ((discovery.get("clients") or {}).get(client)) or {}
    if entry.get("installed") is not True:
        raise ConfigError("%s executable was not discovered" % client)
    result = {
        "client_id": client,
        "project_id": cfg.get("project_id"),
        "enabled": cfg.get("enabled") is True,
        "profile": "PERSONAL_LOCAL",
        "test_only": cfg.get("test_only") is True,
        "real_mode": cfg.get("real_mode") is True,
        "execution_tier": cfg.get("execution_tier"),
        "real_preflight_approved": cfg.get("real_preflight_approved") is True,
        "executable": entry["executable"],
        "executable_sha256": entry.get("sha256"),
        "argv_prefix": list(entry.get("argv_prefix") or []),
        "model": model or cfg.get("model"),
        "timeout_seconds": int(timeout_seconds or cfg.get("timeout_seconds") or 300),
        "max_launches": 1,
        "subscription_status": cfg.get("subscription_status") or "unknown",
    }
    for key in ("sandbox", "approval_policy", "effort", "tools", "allowed_tools",
                "permission_mode", "reasoning_effort", "env_allowlist", "auth_mode"):
        if key in cfg and cfg[key] is not None:
            result[key] = cfg[key]
    env_extra = {}
    if isinstance(entry.get("env_extra"), dict):
        env_extra.update(entry["env_extra"])
    if isinstance(cfg.get("env_extra"), dict):
        env_extra.update(cfg["env_extra"])
    if env_extra:
        result["env_extra"] = env_extra
    return result
