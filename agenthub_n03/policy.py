# -*- coding: utf-8 -*-
"""Mode, model and reasoning policy.

The wizard never picks an expensive model on the user's behalf.  An empty
model choice means "leave the client default untouched".  A model or reasoning
level is only written into a generated plan after an explicit CLI flag.
"""

from __future__ import annotations

MODES = {
    "leader": "leader_only",
    "leader_only": "leader_only",
    "worker": "worker_only",
    "worker_only": "worker_only",
    "both": "both",
    "manual": "manual",
}

EFFORT_LEVELS = ("unspecified", "low", "medium", "high")


def normalize_mode(value: str) -> str:
    key = str(value or "").strip().lower()
    if key not in MODES:
        raise ValueError("unknown mode %r (expected leader/worker/both/manual)" % value)
    return key


def model_choice(record: dict, *, model: str | None = None,
                 reasoning: str | None = None, confirm_expensive: bool = False,
                 confirm_high_effort: bool = False) -> dict:
    catalog = record.get("model_catalog") or {}
    models = [str(item) for item in catalog.get("models") or []]
    expensive = {str(item) for item in catalog.get("expensive_models") or []}
    errors = []
    warnings = []
    selected_model = str(model).strip() if model else None
    if selected_model:
        if models and selected_model not in models:
            errors.append("MODEL_NOT_IN_CATALOG")
        if selected_model in expensive and not confirm_expensive:
            errors.append("EXPENSIVE_MODEL_REQUIRES_CONFIRMATION")
        if selected_model in expensive:
            warnings.append("EXPENSIVE_MODEL_EXPLICIT")
    effort = str(reasoning).strip().lower() if reasoning else "unspecified"
    if effort not in EFFORT_LEVELS:
        errors.append("REASONING_LEVEL_INVALID")
    if effort == "high" and not confirm_high_effort:
        errors.append("HIGH_EFFORT_REQUIRES_CONFIRMATION")
    return {
        "client": record.get("key"),
        "model": selected_model,
        "model_source": "explicit_user" if selected_model else "client_default_untouched",
        "model_is_expensive": bool(selected_model in expensive) if selected_model else False,
        "reasoning": effort,
        "reasoning_source": "explicit_user"
        if reasoning and str(reasoning).strip().lower() != "unspecified" else "unspecified",        "allowed": not errors,
        "errors": errors,
        "warnings": warnings,
        "auto_selected": False,
    }


def mode_view(scan: dict) -> dict:
    index = {item["key"]: item for item in scan.get("clients") or []}
    matrix = scan.get("mode_matrix") or {}
    out = {}
    for mode, keys in matrix.items():
        out[mode] = []
        for key in keys:
            item = index.get(key) or {}
            out[mode].append({
                "client": key,
                "display_name": item.get("display_name"),
                "installed": bool(item.get("installed")),
                "readiness": item.get("readiness_level"),
                "selectable": _selectable(item, mode),
            })
    return {
        "schema": "agenthub.n03.mode-view/1",
        "modes": out,
        "note": "A client can appear in several modes; selectability is evaluated per mode.",
    }


def _selectable(item: dict, mode: str) -> bool:
    key = item.get("key")
    if key == "local":
        return True
    if not item.get("installed"):
        return False
    if item.get("shim_status") == "BROKEN" and not item.get("selected"):
        return False
    if item.get("auth_state") == "MISSING" and key not in {"workbuddy", "workbuddy-intl"}:
        return False
    gates = item.get("gates") or {}
    if gates.get("credential") == "CLOSED":
        return False
    if mode == "manual":
        return gates.get("autostart") == "MANUAL_ONLY"
    if gates.get("autostart") in {"BLOCKED_BILLING_UNKNOWN", "BLOCKED_UNVERIFIED",
                                  "BLOCKED_COOLDOWN", "BLOCKED_QUOTA_UNVERIFIED"}:
        return False
    return True
