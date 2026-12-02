# -*- coding: utf-8 -*-
"""Subscription-aware client selection.

Hard rules encoded here (and tested):
* a disabled / not-installed client is never launched;
* ``quota_exceeded`` / ``expired`` / ``not_logged_in`` is never retried;
* ``subscription_status=unknown`` or ``remaining_quota=null`` is **not**
  assumed to have budget;
* WorkBuddy is never auto-selected (manual handoff only);
* Antigravity/Gemini is never an implicit fallback: it needs both an explicit
  project switch and a recorded budget approval;
* when every external client is unavailable the result is Local or an
  explicit human handoff, not a silent model switch.
"""

from __future__ import annotations

from .config import validate_config

DEFAULT_CAPABILITIES = {
    "text": "AVAILABLE",
    "structured_output": "AVAILABLE",
    "file_write": "AVAILABLE",
    "shell": "AVAILABLE",
}

PROFILES = {
    "code_write": ["text", "file_write", "structured_output"],
    "code_review": ["text", "structured_output"],
    "text_only": ["text"],
    "structured": ["text", "structured_output"],
}

SUBSCRIPTION_BLOCK_REASONS = {
    "expired": "SUBSCRIPTION_EXPIRED",
    "quota_exceeded": "SUBSCRIPTION_QUOTA_EXCEEDED",
    "blocked": "SUBSCRIPTION_BLOCKED",
    "not_logged_in": "CLIENT_AUTH_REQUIRED",
    "unknown": "SUBSCRIPTION_UNKNOWN_NOT_ASSUMED",
}


def _caps(entry):
    caps = dict(DEFAULT_CAPABILITIES)
    caps.update(entry.get("capabilities") or {})
    return caps


def _evaluate(name, entry, required, task, config):
    """Return ``(eligible, reason, detail, retryable)``."""
    if name == "local":
        caps = _caps(entry)
        missing = [cap for cap in required if caps.get(cap) != "AVAILABLE"]
        if missing:
            return False, "LOCAL_CAPABILITY_MISSING", "missing: %s" % ",".join(missing), False
        return True, "LOCAL_DETERMINISTIC", None, False

    if not entry.get("enabled"):
        return False, "CLIENT_DISABLED", "project config disabled this client", False
    if not entry.get("installed", True):
        return False, "CLIENT_NOT_INSTALLED", "executable/installation not found", False

    status = entry.get("subscription_status", "unknown")
    if status != "active":
        return (False, SUBSCRIPTION_BLOCK_REASONS.get(status, "SUBSCRIPTION_BLOCKED"),
                "subscription_status=%s" % status, False)

    remaining = entry.get("remaining_quota")
    if remaining is None:
        return (False, "QUOTA_UNKNOWN_NOT_ASSUMED",
                "remaining_quota is unknown; do not assume budget", False)
    if isinstance(remaining, (int, float)) and remaining <= 0:
        return False, "QUOTA_EXHAUSTED", "remaining_quota=%s" % remaining, False

    if name == "antigravity":
        if not config.get("allow_gemini_fallback"):
            return (False, "GEMINI_FALLBACK_DISABLED",
                    "Gemini/Antigravity fallback is disabled by project config", False)
        if not entry.get("budget_approved"):
            return (False, "BUDGET_NOT_APPROVED",
                    "explicit budget approval is required before any Gemini request", False)

    if name == "workbuddy":
        return (False, "MANUAL_ONLY",
                "WorkBuddy has no verified headless path; manual handoff only", False)

    caps = _caps(entry)
    missing = [cap for cap in required if caps.get(cap) != "AVAILABLE"]
    if missing:
        allow_degraded = bool(task.get("allow_degraded"))
        if allow_degraded and all(caps.get(cap) == "DEGRADED" for cap in missing):
            return True, "ACCEPTED_DEGRADED_CAPABILITY", "degraded: %s" % ",".join(missing), False
        return False, "CAPABILITY_MISMATCH", "missing: %s" % ",".join(missing), False
    return True, "ELIGIBLE", None, False


def select(config, task, *, validation=None):
    profile = task.get("profile", "code_write")
    required = list(task.get("requires") or PROFILES.get(profile, PROFILES["code_write"]))
    validation = validation or validate_config(config)
    if not validation["valid"]:
        return {
            "schema": "agenthub.client-switch.decision/1",
            "task_profile": profile,
            "selected": None,
            "mode": "CONFIG_INVALID",
            "reason": "CONFIG_INVALID",
            "validation": validation,
            "candidates": [],
            "attempts": [],
            "gemini_used": False,
            "fallback": None,
        }

    clients = config.get("clients") or {}
    preference = [name for name in config.get("preference") or [] if name in clients]
    extras = [name for name in clients if name not in preference]
    order = preference + extras

    candidates = []
    selected = None
    manual = None
    for name in order:
        entry = clients[name]
        eligible, reason, detail, retryable = _evaluate(name, entry, required, task, config)
        candidate = {
            "client": name,
            "eligible": eligible,
            "reason": reason,
            "detail": detail,
            "retryable": retryable,
            "attempted": False,
            "capabilities": _caps(entry),
        }
        candidates.append(candidate)
        if eligible and selected is None and name != "local":
            selected = candidate
        if name == "workbuddy":
            manual = candidate

    local = next((item for item in candidates if item["client"] == "local"), None)
    external_present = any(name != "local" for name in clients)
    if selected is None and local and local["eligible"]:
        selected = local
        mode = "LOCAL"
        reason = "LOCAL_FALLBACK" if external_present else "LOCAL_DETERMINISTIC"
    elif selected is not None:
        mode = "AUTO"
        reason = selected["reason"]
    elif manual is not None:
        mode = "HANDOFF"
        reason = "MANUAL_HANDOFF"
    else:
        mode = "BLOCKED"
        reason = "NO_ELIGIBLE_CLIENT"

    if mode == "LOCAL":
        fallback = {"from": candidates[0]["client"], "to": "local", "reason": reason}
    elif mode == "HANDOFF":
        fallback = {"from": candidates[0]["client"], "to": None, "reason": reason}
    else:
        fallback = None

    return {
        "schema": "agenthub.client-switch.decision/1",
        "task_profile": profile,
        "required_capabilities": required,
        "selected": selected["client"] if selected else None,
        "mode": mode,
        "reason": reason,
        "manual_action": (clients.get(manual["client"]) or {}).get("manual_action")
        if manual and mode == "HANDOFF" else None,
        "candidates": candidates,
        "attempts": [],  # selection never spends quota; nothing was attempted
        "gemini_used": False,
        "gemini_note": "antigravity is only eligible when allow_gemini_fallback "
                       "and budget_approved are both explicit",
        "fallback": fallback,
        "validation": validation,
    }
