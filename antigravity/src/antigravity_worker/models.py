# -*- coding: utf-8 -*-
"""Configurable Gemini & Claude model catalog for Antigravity native workers.

Policy guarantees
-----------------
* Supports real ``agy models`` slugs (Gemini 4 Neon/Carbon/Hydrogen/Orchestrator
  and Claude Sonnet/Opus 5.5) plus tier aliases (``flash_lite``, ``flash``, ``pro``).
* Explicitly forbids Codex / OpenAI model IDs.
* Never enables paid overages (``paid_overage_enabled`` is always ``False``).
* Resolution order:
  ``task["model"]`` -> ``os.environ["AGENTHUB_ANTIGRAVITY_MODEL"]`` ->
  ``config["model"]`` -> ``"gemini-4-hydrogen-medium"``.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any

_MODEL_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_FORBIDDEN_MODEL_PATTERN = re.compile(r"(?i)(?:^|[/._-])(codex|gpt-\d+|o[134]|openai)(?:$|[/._-])")
VALID_EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_NATIVE_MODEL = "gemini-4-hydrogen-medium"


@dataclass(frozen=True)
class ModelSpec:
    model_id: str
    family: str  # "tier" | "gemini" | "claude" | "custom"
    display_name: str
    supports_effort: bool = False
    account_tier_dependent: bool = True
    cost_tier: str = "standard"  # "economy" | "standard" | "premium" | "orchestrator"
    tier_fallback: str = "flash"

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "family": self.family,
            "display_name": self.display_name,
            "supports_effort": self.supports_effort,
            "account_tier_dependent": self.account_tier_dependent,
            "cost_tier": self.cost_tier,
            "tier_fallback": self.tier_fallback,
        }


KNOWN_MODELS: dict[str, ModelSpec] = {
    # Tier aliases accepted by agentapi, ConversationService, and subagents
    "flash_lite": ModelSpec("flash_lite", "tier", "Flash Lite Tier", account_tier_dependent=False, cost_tier="economy"),
    "flash": ModelSpec("flash", "tier", "Flash Tier (Default)", account_tier_dependent=False, cost_tier="economy"),
    "pro": ModelSpec("pro", "tier", "Pro Tier", account_tier_dependent=False, cost_tier="standard"),
    # Real `agy models` discovered Gemini slugs (v1.5.21, 2026-12-09; local discovery only)
    "gemini-4-hydrogen-low": ModelSpec("gemini-4-hydrogen-low", "gemini", "Gemini 4 Hydrogen (Low)", supports_effort=True, cost_tier="economy"),
    "gemini-4-hydrogen-medium": ModelSpec("gemini-4-hydrogen-medium", "gemini", "Gemini 4 Hydrogen (Medium)", supports_effort=True, cost_tier="economy"),
    "gemini-4-hydrogen-high": ModelSpec("gemini-4-hydrogen-high", "gemini", "Gemini 4 Hydrogen (High)", supports_effort=True, cost_tier="economy"),
    "gemini-4-hydrogen-xhigh": ModelSpec("gemini-4-hydrogen-xhigh", "gemini", "Gemini 4 Hydrogen (XHigh)", supports_effort=True, cost_tier="standard"),
    "gemini-4-hydrogen": ModelSpec("gemini-4-hydrogen", "gemini", "Gemini 4 Hydrogen", supports_effort=True, cost_tier="economy"),
    "gemini-4-neon-low": ModelSpec("gemini-4-neon-low", "gemini", "Gemini 4 Neon (Low)", supports_effort=True, cost_tier="standard"),
    "gemini-4-neon-medium": ModelSpec("gemini-4-neon-medium", "gemini", "Gemini 4 Neon (Medium)", supports_effort=True, cost_tier="standard"),
    "gemini-4-neon-high": ModelSpec("gemini-4-neon-high", "gemini", "Gemini 4 Neon (High)", supports_effort=True, cost_tier="premium"),
    "gemini-4-neon-xhigh": ModelSpec("gemini-4-neon-xhigh", "gemini", "Gemini 4 Neon (XHigh)", supports_effort=True, cost_tier="premium"),
    "gemini-4-neon": ModelSpec("gemini-4-neon", "gemini", "Gemini 4 Neon", supports_effort=True, cost_tier="standard"),
    "gemini-4-carbon-low": ModelSpec("gemini-4-carbon-low", "gemini", "Gemini 4 Carbon (Low)", supports_effort=True, cost_tier="standard"),
    "gemini-4-carbon-medium": ModelSpec("gemini-4-carbon-medium", "gemini", "Gemini 4 Carbon (Medium)", supports_effort=True, cost_tier="standard"),
    "gemini-4-carbon-high": ModelSpec("gemini-4-carbon-high", "gemini", "Gemini 4 Carbon (High)", supports_effort=True, cost_tier="premium"),
    "gemini-4-carbon": ModelSpec("gemini-4-carbon", "gemini", "Gemini 4 Carbon", supports_effort=True, cost_tier="standard"),
    "gemini-pro-orchestrator-neon": ModelSpec("gemini-pro-orchestrator-neon", "gemini", "Orchestrator (Neon)", cost_tier="orchestrator"),
    "gemini-pro-orchestrator": ModelSpec("gemini-pro-orchestrator", "gemini", "Orchestrator (Carbon)", cost_tier="orchestrator"),
    "gemini-pro-orchestrator-argon": ModelSpec("gemini-pro-orchestrator-argon", "gemini", "Orchestrator (Argon)", cost_tier="orchestrator"),
    "gemini-3.8-flash-high": ModelSpec("gemini-3.8-flash-high", "gemini", "Gemini 3.8 Flash (High)", supports_effort=True, cost_tier="economy"),
    "gemini-4-argon": ModelSpec("gemini-4-argon", "gemini", "Gemini 4 Argon", cost_tier="standard"),
    # Real `agy models` discovered Claude slugs (v1.5.21, 2026-12-09; local discovery only)
    "claude-sonnet-5-5-low": ModelSpec("claude-sonnet-5-5-low", "claude", "Claude Sonnet 5.5 (Low)", supports_effort=True, cost_tier="standard"),
    "claude-sonnet-5-5-medium": ModelSpec("claude-sonnet-5-5-medium", "claude", "Claude Sonnet 5.5 (Medium)", supports_effort=True, cost_tier="standard"),
    "claude-sonnet-5-5-high": ModelSpec("claude-sonnet-5-5-high", "claude", "Claude Sonnet 5.5 (High)", supports_effort=True, cost_tier="premium"),
    "claude-sonnet-5-5": ModelSpec("claude-sonnet-5-5", "claude", "Claude Sonnet 5.5", supports_effort=True, cost_tier="standard"),
    "claude-opus-5-5-low": ModelSpec("claude-opus-5-5-low", "claude", "Claude Opus 5.5 (Low)", supports_effort=True, cost_tier="premium"),
    "claude-opus-5-5-medium": ModelSpec("claude-opus-5-5-medium", "claude", "Claude Opus 5.5 (Medium)", supports_effort=True, cost_tier="premium"),
    "claude-opus-5-5-high": ModelSpec("claude-opus-5-5-high", "claude", "Claude Opus 5.5 (High)", supports_effort=True, cost_tier="premium"),
    "claude-opus-5-5": ModelSpec("claude-opus-5-5", "claude", "Claude Opus 5.5", supports_effort=True, cost_tier="premium"),
}

MODEL_ALIASES: dict[str, str] = {
    "gemini": "gemini-4-hydrogen-medium",
    "gemini-flash": "gemini-4-hydrogen-medium",
    "gemini-fast": "gemini-4-hydrogen-low",
    "gemini-pro": "gemini-4-neon-medium",
    "claude": "claude-sonnet-5-5-medium",
    "claude-sonnet": "claude-sonnet-5-5-medium",
    "claude-opus": "claude-opus-5-5-medium",
}


class AntigravityModelCatalog:
    """Configurable catalog and validator for Antigravity Gemini & Claude models."""

    def __init__(self, config: dict[str, Any] | None = None):
        self.config = dict(config or {})
        self.allowed_models: list[str] | None = self.config.get("allowed_models")
        self.paid_overage_enabled = False  # Strictly disabled by policy

    def is_forbidden(self, model_id: str) -> bool:
        return bool(_FORBIDDEN_MODEL_PATTERN.search(model_id))

    def validate(self, model_id: str, *, effort: str | None = None) -> dict[str, Any]:
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError("MODEL_INVALID: model must be a non-empty string")
        raw = model_id.strip()
        if self.is_forbidden(raw):
            raise ValueError(f"CODEX_DISABLED: forbidden model family '{raw}'")
        canonical = MODEL_ALIASES.get(raw.lower(), raw)
        if self.is_forbidden(canonical):
            raise ValueError(f"CODEX_DISABLED: forbidden model family '{canonical}'")
        if not _MODEL_ID_PATTERN.fullmatch(canonical):
            raise ValueError(f"MODEL_INVALID: illegal model identifier '{raw}'")

        if self.allowed_models is not None:
            allowed_set = {str(item).strip() for item in self.allowed_models}
            if canonical not in allowed_set and raw not in allowed_set:
                raise ValueError(
                    f"MODEL_NOT_ALLOWED: '{canonical}' is not in configured allowed_models"
                )

        if effort is not None and effort not in VALID_EFFORTS:
            raise ValueError(f"EFFORT_INVALID: effort must be one of {VALID_EFFORTS}")

        spec = KNOWN_MODELS.get(canonical)
        if spec is None:
            lowered = canonical.lower()
            if "claude" in lowered:
                family = "claude"
            elif "gemini" in lowered:
                family = "gemini"
            else:
                family = "custom"
            spec = ModelSpec(
                model_id=canonical,
                family=family,
                display_name=canonical,
                supports_effort=(family in {"gemini", "claude"}),
                account_tier_dependent=True,
                cost_tier="standard",
                tier_fallback="flash",
            )
        return {
            **spec.to_dict(),
            "requested_model": raw,
            "effort": effort,
            "paid_overage_enabled": False,
        }

    def describe(self) -> dict[str, Any]:
        return {
            "tiers": [spec.to_dict() for spec in KNOWN_MODELS.values() if spec.family == "tier"],
            "gemini_models": [spec.to_dict() for spec in KNOWN_MODELS.values() if spec.family == "gemini"],
            "claude_models": [spec.to_dict() for spec in KNOWN_MODELS.values() if spec.family == "claude"],
            "aliases": dict(MODEL_ALIASES),
            "valid_efforts": list(VALID_EFFORTS),
            "paid_overage_enabled": False,
            "note": "Model slugs include entries discovered via `agy models`; actual runtime model must be recorded separately as reported_model (or 'unknown' when absent).",
        }


def resolve_model_config(
    config: dict[str, Any] | None = None,
    task: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve and validate effective model + effort from task -> env -> config -> default."""
    cfg = dict(config or {})
    task_dict = dict(task or {})
    if cfg.get("allow_paid_overages") is True or task_dict.get("allow_paid_overages") is True:
        raise ValueError("PAID_OVERAGE_FORBIDDEN: paid overages may not be enabled")

    requested_model = (
        task_dict.get("model")
        or os.environ.get("AGENTHUB_ANTIGRAVITY_MODEL")
        or cfg.get("model")
        or DEFAULT_NATIVE_MODEL
    )
    effort = (
        task_dict.get("effort")
        or os.environ.get("AGENTHUB_ANTIGRAVITY_EFFORT")
        or cfg.get("effort")
    )
    catalog = AntigravityModelCatalog(cfg)
    return catalog.validate(str(requested_model), effort=str(effort) if effort else None)


__all__ = [
    "AntigravityModelCatalog",
    "DEFAULT_NATIVE_MODEL",
    "KNOWN_MODELS",
    "MODEL_ALIASES",
    "ModelSpec",
    "VALID_EFFORTS",
    "resolve_model_config",
]
