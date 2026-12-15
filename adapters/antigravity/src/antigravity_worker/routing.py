# -*- coding: utf-8 -*-
"""Practical model routing for Antigravity native everyday AgentHub workers.

Design rules
------------
* Four everyday routing profiles:
  - ``fast_implementation``: low-cost fast Gemini (``gemini-4-hydrogen-medium``)
  - ``complex_coding``: stronger reasoning Gemini (``gemini-4-neon-medium``)
  - ``independent_review``: cross-family review (``claude-sonnet-5-5-medium``
    when primary is Gemini, or ``gemini-4-neon-medium`` when primary is Claude)
  - ``testing_and_repair``: balanced Gemini (``gemini-4-hydrogen-high``)
* Avoids unnecessary requests to premium models (Opus / XHigh are opt-in only).
* Strictly separates ``requested_model`` from ``reported_model``; when the
  client does not emit a concrete runtime model, ``reported_model`` stays
  ``"unknown"``.
* ``paid_overage_enabled`` is unconditionally ``False``.
"""
from __future__ import annotations

from typing import Any

from .models import AntigravityModelCatalog, resolve_model_config

ROUTING_PROFILES: dict[str, dict[str, Any]] = {
    "fast_implementation": {
        "primary_model": "gemini-4-hydrogen-medium",
        "fallback_models": ["gemini-4-hydrogen-low", "flash"],
        "effort": None,
        "cost_tier": "economy",
        "description": "Routine implementation, scaffolding, doc/config updates without burning premium quota.",
    },
    "complex_coding": {
        "primary_model": "gemini-4-neon-medium",
        "fallback_models": ["claude-sonnet-5-5-medium", "gemini-4-hydrogen-high", "pro"],
        "effort": None,
        "cost_tier": "standard",
        "description": "Multi-file refactors, architecture, non-trivial embedded/AI logic.",
    },
    "independent_review": {
        "primary_model": "claude-sonnet-5-5-medium",
        "fallback_models": ["gemini-4-neon-medium", "gemini-4-carbon-medium"],
        "cross_family_alt": "gemini-4-neon-medium",
        "effort": None,
        "cost_tier": "standard",
        "description": "Cross-family independent review; avoids Opus unless explicitly requested.",
    },
    "testing_and_repair": {
        "primary_model": "gemini-4-hydrogen-high",
        "fallback_models": ["gemini-4-neon-low", "gemini-4-hydrogen-medium", "flash"],
        "effort": None,
        "cost_tier": "economy",
        "description": "Unit/regression test authoring, failure triage, and targeted repair.",
    },
}

ROLE_TO_PROFILE: dict[str, str] = {
    "implement": "fast_implementation",
    "fast_implementation": "fast_implementation",
    "complex_coding": "complex_coding",
    "architect": "complex_coding",
    "review": "independent_review",
    "independent_review": "independent_review",
    "test": "testing_and_repair",
    "repair": "testing_and_repair",
    "testing_and_repair": "testing_and_repair",
}


def build_model_telemetry(
    requested_model: str | None,
    reported_model: str | None = None,
    *,
    requested_effort: str | None = None,
    routing_profile: str | None = None,
) -> dict[str, Any]:
    """Build honest model telemetry keeping requested and reported strictly separate."""
    req = str(requested_model).strip() if requested_model else "unknown"
    rep = str(reported_model).strip() if isinstance(reported_model, str) and reported_model.strip() else "unknown"
    return {
        "requested_model": req,
        "reported_model": rep,
        "model_reported": rep != "unknown",
        "model_matched": (rep == req) if rep != "unknown" else None,
        "requested_effort": requested_effort,
        "routing_profile": routing_profile,
        "paid_overage_enabled": False,
    }


def _select_first_available(candidates: list[str], available_set: set[str] | None) -> str:
    if not available_set:
        return candidates[0]
    for candidate in candidates:
        if candidate in available_set:
            return candidate
    return candidates[0]


def resolve_route(
    profile_or_role: str | None,
    *,
    config: dict[str, Any] | None = None,
    task: dict[str, Any] | None = None,
    discovered_models: list[str] | set[str] | None = None,
    implemented_by_family: str | None = None,
) -> dict[str, Any]:
    """Resolve an everyday routing profile against discovered models and policy."""
    cfg = dict(config or {})
    task_dict = dict(task or {})
    if cfg.get("allow_paid_overages") is True or task_dict.get("allow_paid_overages") is True:
        raise ValueError("PAID_OVERAGE_FORBIDDEN: paid overages may not be enabled")

    profile_name = ROLE_TO_PROFILE.get(str(profile_or_role or "").strip().lower(), "fast_implementation")
    profile = ROUTING_PROFILES[profile_name]

    # Explicit task.model or env override always wins (validated against policy).
    if task_dict.get("model"):
        resolved = resolve_model_config(cfg, task_dict)
        return {
            **resolved,
            "routing_profile": profile_name,
            "selection_source": "task_override",
            "cost_tier": resolved.get("cost_tier", "standard"),
            "paid_overage_enabled": False,
        }

    routing_cfg = (cfg.get("routing_profiles") or {}).get(profile_name) or {}
    available_set = {str(m).strip() for m in discovered_models} if discovered_models else None

    primary = str(routing_cfg.get("primary_model") or profile["primary_model"])
    fallbacks = list(routing_cfg.get("fallback_models") or profile["fallback_models"])

    # Cross-family preference for independent review when implementer family is known
    if profile_name == "independent_review" and implemented_by_family:
        fam = implemented_by_family.strip().lower()
        if fam == "claude":
            alt = str(routing_cfg.get("cross_family_alt") or profile.get("cross_family_alt") or "gemini-4-neon-medium")
            candidates = [alt, primary, *fallbacks]
        else:
            candidates = [primary, *fallbacks]
    else:
        candidates = [primary, *fallbacks]

    chosen = _select_first_available(candidates, available_set)
    effort = task_dict.get("effort") or routing_cfg.get("effort") or profile.get("effort")
    validated = AntigravityModelCatalog(cfg).validate(chosen, effort=effort)
    return {
        **validated,
        "routing_profile": profile_name,
        "selection_source": "routing_profile",
        "candidates_considered": candidates,
        "paid_overage_enabled": False,
    }


class ModelRouter:
    """Reusable router bound to discovered host models and static policy config."""

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        discovered_models: list[str] | set[str] | None = None,
    ):
        self.config = dict(config or {})
        self.discovered_models = sorted({str(m).strip() for m in (discovered_models or []) if str(m).strip()})

    def route(
        self,
        profile_or_role: str,
        *,
        task: dict[str, Any] | None = None,
        implemented_by_family: str | None = None,
    ) -> dict[str, Any]:
        return resolve_route(
            profile_or_role,
            config=self.config,
            task=task,
            discovered_models=self.discovered_models or None,
            implemented_by_family=implemented_by_family,
        )

    def matrix(self) -> dict[str, dict[str, Any]]:
        return {
            name: self.route(name)
            for name in ("fast_implementation", "complex_coding", "independent_review", "testing_and_repair")
        }


__all__ = [
    "ModelRouter",
    "ROLE_TO_PROFILE",
    "ROUTING_PROFILES",
    "build_model_telemetry",
    "resolve_route",
]
