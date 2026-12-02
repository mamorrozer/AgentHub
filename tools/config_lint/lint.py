# -*- coding: utf-8 -*-
"""Schema-aware, read-only lint for AgentHub configuration files."""

from __future__ import annotations

import fnmatch
import hashlib
import json
from pathlib import Path

KNOWN_CLIENTS = ("codex", "opencode", "doubao", "antigravity", "workbuddy", "local")
DEFAULT_ON = ("antigravity", "doubao", "local")
OPT_IN = ("codex", "opencode", "workbuddy")

PERSONAL_FIELDS = {
    "schema", "mode", "workspace_root", "max_parallel", "timeout_seconds",
    "launch_budget", "agents", "panel", "notes",
    "mcpServers", "servers", "tools", "mcp", "allowed_tools",
    "mcp_required_tools", "enabled",
}
PROJECT_FIELDS = {
    "schema", "version", "active_plan", "adapter", "models_path",
    "adapter_config", "max_remediations", "data_policy", "created_at",
}
CLIENT_ENABLE_FIELDS = {"enabled", "executable", "notes"}
SWITCH_TOP_FIELDS = {
    "schema", "project", "preference", "clients", "allow_gemini_fallback",
    "default_task_profile", "updated_at",
}
SWITCH_CLIENT_FIELDS = {
    "enabled", "installed", "subscription_status", "remaining_quota",
    "capabilities", "executable", "notes", "manual_action",
    "budget_approved", "model",
}
SUBSCRIPTION_STATES = {"active", "expired", "quota_exceeded", "blocked",
                       "not_logged_in", "unknown"}
CAPABILITY_STATES = {"AVAILABLE", "DEGRADED", "MANUAL_REQUIRED", "UNKNOWN", "BLOCKED"}
MODES = {"fast", "balanced", "deep"}
STALE_MODELS = {
    "gemini-2.5-pro": "gemini-4-hydrogen-high",
    "gemini-2.5-flash": "gemini-4-hydrogen-medium",
    "gemini-3-pro": "gemini-4-neon-high",
    "gemini-3-flash": "gemini-4-hydrogen-medium",
    "claude-3-5-sonnet": "claude-sonnet-5-5-medium",
    "claude-3-7-sonnet": "claude-sonnet-5-5-medium",
    "claude-sonnet-4": "claude-sonnet-5-5-medium",
    "gpt-4o": "doubao (客户端默认模型)",
    "gpt-4-turbo": "doubao (客户端默认模型)",
    "gpt-3.5-turbo": "doubao (客户端默认模型)",
}
DENIED_BY_MODE = {
    "fast": ["claude-*", "*opus*", "gemini-4-neon-high"],
    "balanced": ["*opus*"],
    "deep": ["*opus*"],
}


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def detect_schema(document, path_name=""):
    declared = document.get("schema") if isinstance(document, dict) else None
    if declared in {"agenthub.personal.config/1", "agenthub.project/1",
                    "agenthub.client-switch.config/1"}:
        return declared
    name = Path(path_name).name.lower()
    if name == "client_enable.json":
        return "agenthub.clients.gate/1"
    if name == "runtime.conf.json":
        return "agenthub.runtime.conf/1"
    if name in {"config.example.json", "config.json"}:
        if "workspace_root" in document or "panel" in document:
            return "agenthub.personal.config/1"
    if "clients" in document and "preference" in document:
        return "agenthub.client-switch.config/1"
    if "active_plan" in document and "adapter" in document:
        return "agenthub.project/1"
    return "UNKNOWN"


def _add(bucket, code, field, message):
    bucket.append({"code": code, "field": field, "message": message})


def _is_abs(value):
    text = str(value).strip()
    return (text.startswith("/") or text.startswith("\\\\")
            or (len(text) > 2 and text[0].isalpha() and text[1] == ":"))


def _check_type(value, expected, field, errors):
    types = {"str": str, "int": int, "bool": bool, "list": list, "dict": dict}
    if not isinstance(value, types[expected]) or (
            expected == "int" and isinstance(value, bool)):
        _add(errors, "E_INVALID_TYPE", field,
             "expected %s" % expected)
        return False
    return True


def _check_range(value, low, high, field, errors):
    if isinstance(value, int) and not isinstance(value, bool) and not low <= value <= high:
        _add(errors, "E_OUT_OF_RANGE", field,
             "value must be between %d and %d" % (low, high))


def _walk_models(document, prefix=""):
    found = []
    if isinstance(document, dict):
        for key, value in document.items():
            path = "%s.%s" % (prefix, key) if prefix else str(key)
            if key in {"model", "models", "model_profile"}:
                found.append((path, value))
            found.extend(_walk_models(value, path))
    elif isinstance(document, list):
        for index, value in enumerate(document):
            found.extend(_walk_models(value, "%s[%d]" % (prefix, index)))
    return found


def _model_names(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def _check_models(document, mode, errors, warnings):
    for path, value in _walk_models(document):
        for model in _model_names(value):
            key = model.strip().lower()
            if key in STALE_MODELS:
                _add(warnings, "W_STALE_MODEL", path,
                     "stale model name; current replacement: %s" % STALE_MODELS[key])
            denied = DENIED_BY_MODE.get(str(mode or "").lower(), [])
            for pattern in denied:
                if fnmatch.fnmatch(key, pattern):
                    _add(errors, "E_MODEL_DENIED_IN_MODE", path,
                         "model is denied in the current mode; no silent replacement")


def _personal(document, errors, warnings):
    for field in ("schema", "mode", "workspace_root", "max_parallel",
                  "timeout_seconds", "launch_budget", "agents", "panel"):
        if field not in document:
            _add(errors, "E_MISSING_FIELD", field, "required field is absent")
    for field in document:
        if field not in PERSONAL_FIELDS:
            _add(warnings, "W_UNKNOWN_FIELD", field, "field is not in the personal schema")

    if "mode" in document:
        if document["mode"] not in {"PERSONAL_LOCAL"}:
            _add(errors, "E_INVALID_VALUE", "mode", "unsupported isolation mode")
    if "workspace_root" in document and isinstance(document["workspace_root"], str):
        root = document["workspace_root"].strip()
        if _is_abs(root):
            _add(errors, "E_HARDCODED_PATH", "workspace_root",
                 "must stay relative to the project root")
        if ".." in Path(root).parts:
            _add(errors, "E_PATH_OUTSIDE_PROJECT", "workspace_root",
                 "must not escape the project root")
    if "max_parallel" in document and _check_type(document["max_parallel"], "int",
                                                   "max_parallel", errors):
        _check_range(document["max_parallel"], 1, 8, "max_parallel", errors)
    if "timeout_seconds" in document and _check_type(document["timeout_seconds"], "int",
                                                     "timeout_seconds", errors):
        _check_range(document["timeout_seconds"], 10, 3600, "timeout_seconds", errors)
    if "launch_budget" in document and _check_type(document["launch_budget"], "int",
                                                    "launch_budget", errors):
        _check_range(document["launch_budget"], 0, 50, "launch_budget", errors)
    agents = document.get("agents")
    if isinstance(agents, list):
        seen = set()
        for name in agents:
            if not isinstance(name, str) or name not in KNOWN_CLIENTS:
                _add(errors, "E_UNKNOWN_CLIENT", "agents", "agent is not in the registry")
                continue
            if name in seen:
                _add(warnings, "W_DUPLICATE_AGENT", "agents", "agent listed twice")
            seen.add(name)
            if name == "workbuddy":
                _add(warnings, "W_MANUAL_ONLY", "agents",
                     "WorkBuddy has no proven headless path; manual only")
            if name == "opencode":
                _add(warnings, "W_QUOTA_BLOCKED", "agents",
                     "OpenCode is currently quota-blocked and not default-enabled")
    elif "agents" in document:
        _add(errors, "E_INVALID_TYPE", "agents", "expected list")

    panel = document.get("panel")
    if isinstance(panel, dict):
        for field in ("host", "port"):
            if field not in panel:
                _add(errors, "E_MISSING_FIELD", "panel." + field, "required field is absent")
        if isinstance(panel.get("host"), str) and panel["host"].strip() == "0.0.0.0":
            _add(warnings, "W_BIND_ALL_INTERFACES", "panel.host",
                 "server would listen on all interfaces")
        if "port" in panel and _check_type(panel["port"], "int", "panel.port", errors):
            _check_range(panel["port"], 1, 65535, "panel.port", errors)
    elif "panel" in document:
        _add(errors, "E_INVALID_TYPE", "panel", "expected object")


def _project(document, errors, warnings, base):
    for field in ("schema", "version", "active_plan", "adapter",
                  "max_remediations", "data_policy"):
        if field not in document:
            _add(errors, "E_MISSING_FIELD", field, "required field is absent")
    for field in document:
        if field not in PROJECT_FIELDS:
            _add(warnings, "W_UNKNOWN_FIELD", field, "field is not in the project schema")
    if document.get("schema") not in (None, "agenthub.project/1"):
        _add(errors, "E_INVALID_VALUE", "schema", "unsupported project schema")
    adapter = document.get("adapter")
    if adapter is not None and adapter not in {"local", "doubao-cli"}:
        _add(errors, "E_UNKNOWN_PROJECT", "adapter",
             "adapter is not part of the known project registry")
    if "max_remediations" in document and _check_type(document["max_remediations"],
                                                      "int", "max_remediations", errors):
        _check_range(document["max_remediations"], 0, 10, "max_remediations", errors)
    plan = document.get("active_plan")
    if isinstance(plan, str) and plan.strip():
        absolute = _is_abs(plan)
        if absolute:
            _add(warnings, "W_ABSOLUTE_ACTIVE_PLAN", "active_plan",
                 "engine accepts absolute plans, but it is machine-specific")
        if base:
            candidate = Path(plan) if absolute else Path(base) / plan
            if not candidate.is_file():
                _add(errors, "E_UNKNOWN_PROJECT", "active_plan",
                     "active plan file does not exist")
            elif not candidate.resolve().is_relative_to(Path(base).resolve()):
                _add(errors, "E_PATH_OUTSIDE_PROJECT", "active_plan",
                     "active plan escapes the project root")
        elif not absolute:
            _add(warnings, "W_PROJECT_ROOT_UNKNOWN", "active_plan",
                 "no --base supplied; existence was not checked")
    elif "active_plan" in document:
        _add(errors, "E_INVALID_TYPE", "active_plan", "expected non-empty string")
    models_path = document.get("models_path")
    if models_path:
        if _is_abs(models_path):
            _add(warnings, "W_ABSOLUTE_EXECUTABLE_PATH", "models_path",
                 "absolute path is machine-specific")
        elif base and not (Path(base) / models_path).exists():
            _add(warnings, "W_PATH_MISSING", "models_path", "path does not exist")


def _client_enable(document, errors, warnings):
    for name, entry in document.items():
        if name not in KNOWN_CLIENTS:
            _add(errors, "E_UNKNOWN_CLIENT", name, "unknown agent entry")
            continue
        if not isinstance(entry, dict):
            _add(errors, "E_INVALID_TYPE", name, "agent entry must be an object")
            continue
        for field in entry:
            if field not in CLIENT_ENABLE_FIELDS:
                _add(warnings, "W_UNKNOWN_FIELD", "%s.%s" % (name, field),
                     "field is not in the client gate schema")
        if "enabled" in entry and not isinstance(entry["enabled"], bool):
            _add(errors, "E_INVALID_TYPE", name + ".enabled", "expected bool")
        exe = entry.get("executable")
        if isinstance(exe, str) and _is_abs(exe):
            _add(warnings, "W_ABSOLUTE_EXECUTABLE_PATH", name + ".executable",
                 "absolute executable is machine-specific")
        if "enabled" not in entry and name in DEFAULT_ON:
            _add(warnings, "W_DEFAULT_AUTHORIZATION_INHERITED", name,
                 "enabled defaults to true without explicit project opt-in")
        if entry.get("enabled") is True and not exe and name not in {"local", "antigravity"}:
            _add(warnings, "W_AUTHORIZATION_WITHOUT_CAPABILITY", name,
                 "enabled without a verified executable")
        if name == "workbuddy" and entry.get("enabled") is True:
            _add(warnings, "W_MANUAL_ONLY", name, "WorkBuddy remains manual-only")


def _client_switch(document, errors, warnings):
    for field in document:
        if field not in SWITCH_TOP_FIELDS:
            _add(warnings, "W_UNKNOWN_FIELD", field, "field not in switch schema")
    clients = document.get("clients")
    if not isinstance(clients, dict) or not clients:
        _add(errors, "E_MISSING_FIELD", "clients", "non-empty client map required")
        return
    for name, entry in clients.items():
        if name not in KNOWN_CLIENTS:
            _add(errors, "E_UNKNOWN_CLIENT", "clients." + name, "unknown client")
        if not isinstance(entry, dict):
            _add(errors, "E_INVALID_TYPE", "clients." + name, "expected object")
            continue
        for field in entry:
            if field not in SWITCH_CLIENT_FIELDS:
                _add(warnings, "W_UNKNOWN_FIELD", "clients.%s.%s" % (name, field),
                     "field not in switch client schema")
        if "enabled" in entry and not isinstance(entry["enabled"], bool):
            _add(errors, "E_INVALID_TYPE", "clients.%s.enabled" % name, "expected bool")
        status = entry.get("subscription_status")
        if status is not None and status not in SUBSCRIPTION_STATES:
            _add(errors, "E_INVALID_VALUE", "clients.%s.subscription_status" % name,
                 "unknown subscription state")
        if entry.get("enabled") is True:
            if status in {"expired", "quota_exceeded", "blocked", "not_logged_in"}:
                _add(errors, "E_%s_ENABLED" % status.upper(),
                     "clients.%s.enabled" % name,
                     "client is enabled while subscription is %s" % status)
            if status in {None, "unknown"}:
                _add(warnings, "W_DEFAULT_AUTHORIZATION_INHERITED",
                     "clients.%s.enabled" % name,
                     "enabled without a verified subscription state")
            quota = entry.get("remaining_quota")
            if isinstance(quota, int) and quota <= 0:
                _add(errors, "E_QUOTA_ZERO_ENABLED", "clients.%s.remaining_quota" % name,
                     "enabled with no remaining quota")
        capabilities = entry.get("capabilities")
        if capabilities is not None:
            if not isinstance(capabilities, dict):
                _add(errors, "E_INVALID_TYPE", "clients.%s.capabilities" % name,
                     "expected object")
            else:
                for key, value in capabilities.items():
                    if value not in CAPABILITY_STATES:
                        _add(errors, "E_INVALID_VALUE",
                             "clients.%s.capabilities.%s" % (name, key),
                             "unknown capability state")
    preference = document.get("preference")
    if not isinstance(preference, list) or not preference:
        _add(errors, "E_MISSING_FIELD", "preference", "non-empty preference required")
    else:
        for name in preference:
            if name not in clients:
                _add(errors, "E_UNKNOWN_PROJECT", "preference",
                     "preference names an undefined client")
    fallback = document.get("allow_gemini_fallback")
    if fallback not in (None, True, False):
        _add(errors, "E_INVALID_TYPE", "allow_gemini_fallback", "expected bool")
    if fallback is True:
        anti = clients.get("antigravity") or {}
        if not anti.get("budget_approved"):
            _add(warnings, "W_GEMINI_BUDGET_NOT_APPROVED", "allow_gemini_fallback",
                 "Gemini fallback is requested without an explicit budget approval")


def lint_document(document, path_name="config.json", base=None):
    errors, warnings = [], []
    schema = detect_schema(document, path_name)
    if schema == "UNKNOWN":
        _add(errors, "E_UNKNOWN_SCHEMA", "schema",
             "schema not recognized; configuration is blocked")
    elif schema == "agenthub.personal.config/1":
        _personal(document, errors, warnings)
    elif schema == "agenthub.project/1":
        _project(document, errors, warnings, base)
    elif schema == "agenthub.clients.gate/1":
        _client_enable(document, errors, warnings)
    elif schema == "agenthub.client-switch.config/1":
        _client_switch(document, errors, warnings)
    elif schema == "agenthub.runtime.conf/1":
        if not isinstance(document.get("data_root"), str):
            _add(errors, "E_MISSING_FIELD", "data_root", "required string")
    mode = document.get("mode")
    if mode in MODES:
        _check_models(document, mode, errors, warnings)
    else:
        _check_models(document, None, errors, warnings)
    valid = not errors
    return {
        "schema": schema,
        "path_name": Path(path_name).name,
        "valid": valid,
        "dispatch_allowed": valid and schema != "UNKNOWN",
        "blocked": not (valid and schema != "UNKNOWN"),
        "errors": errors,
        "warnings": warnings,
        "read_only": True,
        "values_printed": False,
    }


def lint_file(path, base=None):
    path = Path(path)
    if not path.is_file():
        return {"schema": "UNKNOWN", "path_name": path.name, "valid": False,
                "dispatch_allowed": False, "blocked": True,
                "errors": [{"code": "E_NO_VALID_CONFIG", "field": "<file>",
                            "message": "configuration file is absent"}],
                "warnings": [], "read_only": True, "values_printed": False}
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return {"schema": "UNKNOWN", "path_name": path.name, "valid": False,
                "dispatch_allowed": False, "blocked": True,
                "errors": [{"code": "E_NO_VALID_CONFIG", "field": "<file>",
                            "message": "configuration is not valid JSON (%s)"
                                       % type(exc).__name__}],
                "warnings": [], "read_only": True, "values_printed": False}
    if not isinstance(document, dict) or not document:
        return {"schema": "UNKNOWN", "path_name": path.name, "valid": False,
                "dispatch_allowed": False, "blocked": True,
                "errors": [{"code": "E_NO_VALID_CONFIG", "field": "<file>",
                            "message": "configuration is empty or not an object"}],
                "warnings": [], "read_only": True, "values_printed": False}
    report = lint_document(document, path.name, base=base)
    report["sha256"] = _sha256(path)
    return report
