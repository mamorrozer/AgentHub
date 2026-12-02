"""Static configuration loading and fixed agent identity.

Rules enforced here (DISPATCHER_V02_SPEC.md section 5):
  * agent_id is fixed in adapter configuration;
  * a task/prompt value can NEVER override it.
"""

from __future__ import annotations

import json
import os

_HERE = os.path.dirname(os.path.abspath(__file__))


class IdentityError(ValueError):
    """Raised when a task attempts to override the configured agent identity."""


class ConfigError(ValueError):
    """Raised for missing/invalid configuration."""


def load_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def load_models(path=None):
    return load_json(path or os.path.join(_HERE, "configs", "models.example.json"))


def load_routes(path=None):
    return load_json(path or os.path.join(_HERE, "configs", "routes.example.json"))


def get_profile(models_cfg, profile_name):
    try:
        return models_cfg["profiles"][profile_name]
    except KeyError as exc:
        raise ConfigError(f"unknown profile: {profile_name}") from exc


def resolve_agent_id(task, profile):
    """Return the configured agent_id, rejecting any override attempt.

    The task prompt is never inspected for identity: the configured value is
    the only authoritative source.
    """
    configured = profile.get("agent_id")
    if not configured:
        raise ConfigError("profile has no configured agent_id")
    supplied = task.get("agent_id") if isinstance(task, dict) else None
    if supplied is not None and supplied != configured:
        raise IdentityError(
            "agent_id override rejected: configured=%r supplied=%r" % (configured, supplied)
        )
    # Never derive identity from prompt text.
    return configured
