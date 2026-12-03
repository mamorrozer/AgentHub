# -*- coding: utf-8 -*-
"""Load and validate the low-cost mode policy.

Resolution order (later files win, but only for keys they actually define):

1. defaults embedded here (safe, conservative);
2. ``<repo>/config/cost_mode.json`` (the shipped template);
3. ``<project>/.agenthub_personal/cost_mode.json`` (owner opt-in/override);
4. the ``cost_mode`` block of the workflow being planned.

Activation is explicit.  A tree that merely contains
``config/cost_mode.json`` does not change existing behaviour for a project
until that project or its workflow opts in, so the frozen v0.2.0 tests keep
their original semantics.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

SCHEMA = "agenthub.cost_mode/1"

ROLE_NAMES = ("developer", "integration", "fix", "hard_problem", "ui_polish",
              "coordinator", "local_ops", "free_worker")
ONLINE_CLIENTS = {"deepseek", "codex", "doubao", "workbuddy", "workbuddy-intl",
                  "opencode"}
EXTERNAL_CLIENTS = {"chatgpt"}
LOCAL_CLIENTS = {"local"}

DEFAULT_POLICY = {
    "schema": SCHEMA,
    "version": "1.0.0",
    "enabled": True,
    "mode": "low_cost",
    "roles": {
        "developer": {"client": "deepseek", "model": "deepseek-flash",
                      "reasoning_effort": "low", "requires_user_selection": False},
        "integration": {"client": "deepseek", "model": "deepseek-flash",
                        "reasoning_effort": "low", "requires_user_selection": False},
        "fix": {"client": "deepseek", "model": "deepseek-flash",
                "reasoning_effort": "low", "requires_user_selection": False},
        "hard_problem": {"client": "codex", "model": "gpt-6.1-terra",
                         "reasoning_effort": "medium", "requires_user_selection": True},
        "ui_polish": {"client": "codex", "model": "gpt-6.1-terra",
                      "reasoning_effort": "medium", "requires_user_selection": True},
        "coordinator": {"client": "chatgpt", "model": None, "external_only": True,
                        "auto_api": False, "requires_user_selection": False},
        "local_ops": {"client": "local", "model": "local/deterministic",
                      "zero_model": True, "requires_user_selection": False},
        "free_worker": {"client": "workbuddy-intl", "model": "deepseek-v4.1-flash",
                        "reasoning_effort": "low", "requires_user_selection": True,
                        "free_tier": True, "requires_verified_quota": True},
    },
    "planning": {
        "default_route": "single_worker",
        "max_workers_for_simple": 1,
        "skip_plan": {"enabled": True, "files_touched_lte": 3,
                      "independent_tracks_lte": 1, "modules_lte": 1,
                      "risk": ["low", "medium"], "needs_review": False},
        "skip_review": {"enabled": True, "risk": ["low"], "files_touched_lte": 3,
                        "needs_review": False},
        "force_plan": {"independent_tracks_gte": 2, "modules_gte": 2,
                       "dependency_depth_gte": 3, "risk": ["high", "critical"],
                       "needs_review": True, "shared_write_target": True},
        "reuse_same_task_session": True,
        "max_replans_per_task": 1,
    },
    "context": {
        "memory": "on_demand", "max_memory_chars": 2400,
        "memory_scope": ["goal", "constraints", "decisions", "interfaces",
                         "open_questions"],
        "copy_full_history": False,
        "tool_result": "summary_then_cursor_then_raw",
        "tool_summary_chars": 600, "inline_raw_chars": 1200,
        "raw_store": ".agenthub_personal/cost_mode/tool_cache",
    },
    "session": {
        "reuse": True, "fresh_chars": 2400, "max_resume_ratio": 1.25,
        "prefer_same_task": True,
        "resumable_clients": ["deepseek", "codex", "codex-deep", "doubao", "workbuddy",
                              "workbuddy-intl"],
        "blocked_statuses": ["UNCERTAIN", "UNKNOWN", "FAILED", "BLOCKED",
                             "CANCELLED", "MANUAL_RECONCILE"],
    },
    "limits": {
        "per_task_launches": 2, "per_client_launches_per_task": 1,
        "per_project_launches_per_hour": 20, "hard_cap_per_request": 4,
        "unit": "launch",
        "count_from": ["state.steps", "events.jsonl", "client_sessions.json",
                       "workers launch_fact.json"],
    },
    "buckets": {"aliases": {"codex-deep": "codex"}, "deny_dual_reservation": True,
                "deny_alias_seed": True},
    "blocks": {"on_quota_exhausted": True, "on_unknown_billing_source": True,
               "on_auth_failure": True, "on_model_not_in_catalog": True,
               "never_retry_cheaper": True, "return_code_prefix": "COST_MODE_"},
    "pricing": {"currency": "CNY", "verified_prices": {},
                "default_per_1k_tokens": None},
}


class PolicyError(ValueError):
    pass


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _read(path: Path) -> dict:
    try:
        body = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return body if isinstance(body, dict) else {}


def _deep_merge(base: dict, overlay: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (overlay or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _validate(policy: dict, sources: list) -> dict:
    if str(policy.get("schema") or "") != SCHEMA:
        raise PolicyError("cost_mode policy schema must be %r (sources: %s)"
                          % (SCHEMA, ", ".join(sources)))
    for name in ROLE_NAMES:
        block = (policy.get("roles") or {}).get(name)
        if not isinstance(block, dict) or not block.get("client"):
            raise PolicyError("role %r is missing a client (sources: %s)"
                              % (name, ", ".join(sources)))
        client = str(block["client"]).lower()
        known = ONLINE_CLIENTS | EXTERNAL_CLIENTS | LOCAL_CLIENTS
        if client not in known:
            raise PolicyError("role %r names unknown client %r"
                              % (name, block["client"]))
        if client == "codex" and not block.get("requires_user_selection"):
            raise PolicyError(
                "role %r routes to Codex without an explicit user selection gate"
                % name)
        if str(block.get("reasoning_effort") or "") not in (
                "", "low", "medium", "high", "minimal"):
            raise PolicyError("role %r has an unsupported reasoning effort %r"
                              % (name, block.get("reasoning_effort")))
    for key in ("per_task_launches", "per_client_launches_per_task",
                "per_project_launches_per_hour", "hard_cap_per_request"):
        value = (policy.get("limits") or {}).get(key)
        if not isinstance(value, int) or value < 1:
            raise PolicyError("limits.%s must be a positive integer" % key)
    aliases = (policy.get("buckets") or {}).get("aliases") or {}
    if not isinstance(aliases, dict):
        raise PolicyError("buckets.aliases must be an object")
    return policy


def load(project=None, workflow=None, root=None) -> dict:
    """Return the effective policy plus provenance."""
    base = Path(root).resolve() if root else repo_root()
    sources = ["defaults"]
    policy = copy.deepcopy(DEFAULT_POLICY)

    shipped = base / "config" / "cost_mode.json"
    if shipped.is_file():
        policy = _deep_merge(policy, _read(shipped))
        sources.append(str(shipped))

    project_dir = Path(project).resolve() if project else None
    project_file = (project_dir / ".agenthub_personal" / "cost_mode.json"
                    if project_dir else None)
    if project_file and project_file.is_file():
        policy = _deep_merge(policy, _read(project_file))
        sources.append(str(project_file))

    workflow_block = (workflow or {}).get("cost_mode")
    if isinstance(workflow_block, dict) and workflow_block:
        policy = _deep_merge(policy, workflow_block)
        sources.append("workflow:cost_mode")

    policy = _validate(policy, sources)
    policy["_sources"] = sources
    policy["_project"] = str(project_dir) if project_dir else None
    policy["_opt_in"] = bool(
        (project_file and project_file.is_file())
        or isinstance(workflow_block, dict))
    return policy


def is_active(policy: dict) -> bool:
    return bool(policy.get("enabled")) and bool(policy.get("_opt_in"))


def role(policy: dict, name: str) -> dict:
    block = dict((policy.get("roles") or {}).get(name) or {})
    if not block:
        raise PolicyError("unknown cost-mode role %r" % name)
    block["role"] = name
    return block


def limits(policy: dict) -> dict:
    return dict(policy.get("limits") or {})


def bucket_aliases(policy: dict) -> dict:
    return dict((policy.get("buckets") or {}).get("aliases") or {})


def describe(policy: dict) -> dict:
    """Small, user-facing summary; no secrets, no absolute project path."""
    return {
        "schema": SCHEMA,
        "active": is_active(policy),
        "mode": policy.get("mode"),
        "sources": policy.get("_sources"),
        "roles": {name: {"client": (policy["roles"][name] or {}).get("client"),
                         "model": (policy["roles"][name] or {}).get("model"),
                         "requires_user_selection": bool(
                             (policy["roles"][name] or {}).get("requires_user_selection"))}
                  for name in ROLE_NAMES},
        "limits": limits(policy),
        "buckets": {"aliases": bucket_aliases(policy)},
    }
