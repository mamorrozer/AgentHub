# -*- coding: utf-8 -*-
"""Project-level client switch config.

Schema is intentionally small and fixture-friendly so a project owner can
remove/disable a client by editing one JSON file, without code changes.
"""

from __future__ import annotations

import json
from pathlib import Path

KNOWN_CLIENTS = ("codex", "opencode", "doubao", "antigravity", "workbuddy", "local")
KNOWN_CLIENT_FIELDS = {
    "enabled", "installed", "subscription_status", "remaining_quota",
    "capabilities", "executable", "notes", "manual_action",
    "budget_approved", "model",
}
KNOWN_TOP_FIELDS = {
    "schema", "project", "preference", "clients", "allow_gemini_fallback",
    "default_task_profile", "updated_at",
}
SUBSCRIPTION_STATES = {"active", "expired", "quota_exceeded", "blocked",
                       "not_logged_in", "unknown"}
CAPABILITY_STATES = {"AVAILABLE", "DEGRADED", "MANUAL_REQUIRED", "UNKNOWN", "BLOCKED"}


def validate_config(document):
    """Return ``{valid, errors, warnings}``; never raises on bad input."""
    errors, warnings = [], []
    if not isinstance(document, dict):
        return {"valid": False, "errors": ["config must be a JSON object"], "warnings": []}
    for key in document:
        if key not in KNOWN_TOP_FIELDS:
            warnings.append("unknown top-level field: %s" % key)
    clients = document.get("clients")
    if not isinstance(clients, dict) or not clients:
        errors.append("clients must be a non-empty object")
        clients = {}
    for name, entry in clients.items():
        if name not in KNOWN_CLIENTS:
            warnings.append("unknown client: %s" % name)
        if not isinstance(entry, dict):
            errors.append("client %s must be an object" % name)
            continue
        for field in entry:
            if field not in KNOWN_CLIENT_FIELDS:
                warnings.append("client %s: unknown field %s" % (name, field))
        status = entry.get("subscription_status")
        if status is not None and status not in SUBSCRIPTION_STATES:
            errors.append("client %s: invalid subscription_status %r" % (name, status))
        caps = entry.get("capabilities")
        if caps is not None:
            if not isinstance(caps, dict):
                errors.append("client %s: capabilities must be an object" % name)
            else:
                for key, value in caps.items():
                    if value not in CAPABILITY_STATES:
                        errors.append("client %s: invalid capability %s=%r"
                                      % (name, key, value))
    preference = document.get("preference")
    if not isinstance(preference, list) or not preference:
        errors.append("preference must be a non-empty list")
    else:
        for name in preference:
            if name not in clients:
                errors.append("preference names undefined client: %s" % name)
    if document.get("allow_gemini_fallback") not in (None, True, False):
        errors.append("allow_gemini_fallback must be boolean")
    return {"valid": not errors, "errors": errors, "warnings": warnings}


def load_config(path):
    path = Path(path)
    if not path.is_file():
        return {"schema": "agenthub.client-switch.config/1", "clients": {},
                "preference": []}, {"valid": False,
                                     "errors": ["config file not found: %s" % path],
                                     "warnings": []}
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return {"schema": "agenthub.client-switch.config/1", "clients": {},
                "preference": []}, {"valid": False,
                                     "errors": ["invalid JSON: %s" % exc],
                                     "warnings": []}
    return document, validate_config(document)
