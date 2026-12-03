"""Configuration loading and fail-closed validation for the K01 adapter.

The configuration is the authorization contract: a missing or unconfirmed
billing / authorization statement disables the adapter instead of defaulting
to "probably fine".  No credential value is ever accepted here; only the
*names* of environment variables that the Host broker may materialize at
launch time.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

SCHEMA = "agenthub.k01.deepseek-worker-config/1"

PERMISSION_MODES = {"default", "acceptEdits", "plan", "dontAsk"}
PROFILES = {"PERSONAL_LOCAL", "ENTERPRISE"}
BILLING_SOURCES = {"api_key", "subscription", "included_quota", "unknown"}
SAFE_TOOL_NAMES = {"Read", "Glob", "Grep", "Edit", "Write", "NotebookEdit", "TodoWrite"}
DENIED_BY_DEFAULT = {"Task", "Agent", "Skill", "Workflow", "WebFetch", "WebSearch"}

_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
_ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]{2,80}$")
_SECRET_KEY = re.compile(
    r"(?i)(^|[_.-])(token|secret|password|passwd|apikey|api_key|access_key|"
    r"private_key|credential|cookie|authorization)([_.-]|$)"
)
_SECRET_VALUE = re.compile(
    r"(?i)\b(?:sk|api|secret|token|gh[pousr]|xox[baprs])[-_][A-Za-z0-9_-]{16,}\b"
    r"|\bBearer\s+[A-Za-z0-9._~+/=-]{16,}\b"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
)

DEFAULT_CONFIG = {
    "schema": SCHEMA,
    "enabled": False,
    "profile": "PERSONAL_LOCAL",
    "test_only": True,
    "preflight_approved": False,
    "real_preflight_approved": False,
    "adapter_id": "deepseek-worker-adapter",
    "client_id": "deepseek",
    "core_root": None,
    "project": None,
    "executable": None,
    "executable_sha256": None,
    "argv_prefix": [],
    "client_version": "2.1.140",
    "model": None,
    "model_aliases": [],
    "vendor": {
        "name": "deepseek",
        "model_provider": "DeepSeek (Anthropic-compatible endpoint)",
        "base_url": "https://api.deepseek.com/anthropic",
    },
    "output_format": "stream-json",
    "permission_mode": "acceptEdits",
    "allowed_tools": ["Read", "Glob", "Grep", "Edit", "Write"],
    "disallowed_tools": sorted(DENIED_BY_DEFAULT),
    "include_partial_messages": False,
    "max_turns": None,
    "max_budget_usd": None,
    "effort": None,
    "fallback_model": None,
    "timeout_seconds": 300,
    "leaf_mode": True,
    "session": {"persist": True, "fork_on_resume": False},
    "settings_isolation": {
        "strict_mcp_config": True,
        "setting_sources": ["project"],
        "disable_extra_settings": True,
    },
    "write_policy": {
        "allow": ["**"],
        "deny": [".git/**", ".agenthub_personal/**", "**/*.pem", "**/*.key",
                 "**/*.p12", "**/id_rsa", "**/id_ed25519", "**/.env"],
        "allow_add_dirs": [],
    },
    "credential_env": {"names": [], "require_host_injection": True},
    "env": {"allowlist": [], "extras": {}},
    "billing": {"source": "unknown", "confirmed": False,
                "confirmed_by": None, "confirmed_at": None, "note": None},
    "authorization": {"mode": "bridge", "verified": False, "grant_id": None,
                      "verified_by": None, "verified_at": None,
                      "allow_project_without_declaration": False},
    "budget": {"max_model_requests": 0, "max_model_requests_per_day": 0,
               "max_launches": 1, "ledger_path": None},
    "output_schema": None,
    "require_structured_output": False,
    "discovery": {"cache_path": None, "max_age_seconds": 86400},
}


class ConfigError(ValueError):
    def __init__(self, code, detail):
        super().__init__("%s: %s" % (code, detail))
        self.code = code
        self.detail = detail


def _merge(defaults, value):
    if not isinstance(value, dict):
        return json.loads(json.dumps(defaults))
    merged = json.loads(json.dumps(defaults))
    for key, item in value.items():
        if isinstance(item, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], item)
        else:
            merged[key] = item
    return merged


def _walk_strings(value, path=()):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _walk_strings(item, path + (str(key),))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            yield from _walk_strings(item, path + (str(index),))
    elif isinstance(value, str):
        yield path, value


def _secret_free(document):
    """Reject a config that carries a credential instead of a credential name."""
    for path, text in _walk_strings(document):
        key = path[-1] if path else ""
        parent = path[-2] if len(path) >= 2 else ""
        # credential_env.names intentionally contains variable names.
        if parent == "names" and path[-3:-1] == ("credential_env", "names"):
            continue
        if _SECRET_KEY.search(key) and text.strip():
            if key in {"model_provider", "confirmed_by", "verified_by", "note"}:
                continue
            raise ConfigError("CONFIG_SECRET_REFUSED",
                              "%s looks like a credential field" % ".".join(path))
        if _SECRET_VALUE.search(text):
            raise ConfigError("CONFIG_SECRET_REFUSED",
                              "%s contains a credential-shaped value" % ".".join(path))


def normalize_config(document):
    if not isinstance(document, dict):
        raise ConfigError("CONFIG_INVALID", "config must be a JSON object")
    if document.get("schema") not in (None, SCHEMA):
        raise ConfigError("CONFIG_INVALID", "unexpected config schema")
    config = _merge(DEFAULT_CONFIG, document)
    config["schema"] = SCHEMA
    _secret_free(config)
    return config


def load_config(path):
    path = Path(path).resolve()
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ConfigError("CONFIG_UNREADABLE", str(exc)) from exc
    try:
        document = json.loads(raw)
    except ValueError as exc:
        raise ConfigError("CONFIG_INVALID", "config is not JSON: %s" % exc) from exc
    config = normalize_config(document)
    config["_config_path"] = str(path)
    config["_config_sha256"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return config


def compute_file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_reference_path(value, base_dir):
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = Path(base_dir) / candidate
    return candidate


def validate(config, *, mode="real"):
    """Return a list of ``(code, detail)`` problems; empty means launchable."""
    problems = []
    config = config or {}

    if config.get("enabled") is not True:
        problems.append(("CLIENT_NOT_AVAILABLE", "config.enabled is not true"))

    profile = str(config.get("profile") or "").upper()
    if profile not in PROFILES:
        problems.append(("PROFILE_INVALID", "profile must be one of %s" % sorted(PROFILES)))

    if mode == "real":
        approval_key = "real_preflight_approved"
    else:
        approval_key = "preflight_approved"
    if config.get(approval_key) is not True:
        problems.append(("PREFLIGHT_NOT_APPROVED", "%s is not true" % approval_key))

    executable = config.get("executable")
    if not isinstance(executable, str) or not executable:
        problems.append(("CLIENT_NOT_AVAILABLE", "executable is not configured"))
    else:
        path = Path(executable)
        if not path.is_absolute():
            problems.append(("CLIENT_NOT_AVAILABLE", "executable must be an absolute path"))
        elif not path.is_file():
            problems.append(("CLIENT_NOT_AVAILABLE", "executable is not a regular file"))
        else:
            pin = config.get("executable_sha256")
            if mode == "real" or pin:
                if not isinstance(pin, str) or not _HEX64.match(pin):
                    problems.append(("BINARY_PIN_MISSING", "executable_sha256 must be 64 hex"))
                else:
                    try:
                        actual = compute_file_sha256(path)
                    except OSError as exc:
                        problems.append(("CLIENT_NOT_AVAILABLE", "cannot hash executable: %s" % exc))
                        actual = None
                    if actual and actual.lower() != pin.lower():
                        problems.append(("BINARY_PIN_MISMATCH", "executable SHA-256 differs from pin"))

    argv_prefix = config.get("argv_prefix")
    if not isinstance(argv_prefix, list) or not all(isinstance(x, str) for x in argv_prefix):
        problems.append(("CONFIG_INVALID", "argv_prefix must be a list of strings"))

    vendor = config.get("vendor") if isinstance(config.get("vendor"), dict) else {}
    if str(vendor.get("name") or "").lower() not in {"deepseek", "anthropic-compatible"}:
        problems.append(("VENDOR_INVALID", "vendor.name must be deepseek or anthropic-compatible"))
    base_url = str(vendor.get("base_url") or "")
    if not base_url.startswith("https://"):
        problems.append(("VENDOR_INVALID", "vendor.base_url must be an https endpoint"))

    model = config.get("model")
    if not isinstance(model, str) or not model.strip():
        problems.append(("MODEL_REQUIRED", "an explicit vendor model id is required"))
    elif str(config.get("model_alias_allowed") or "").lower() in {"1", "true", "yes"}:
        problems.append(("MODEL_ALIAS_NOT_ALLOWED", "vendor aliases cannot prove the served model"))

    if config.get("output_format") != "stream-json":
        problems.append(("CONFIG_INVALID", "output_format must be stream-json"))
    if config.get("permission_mode") not in PERMISSION_MODES:
        problems.append(("CONFIG_INVALID", "permission_mode %r is not allowed" %
                         config.get("permission_mode")))
    if config.get("permission_mode") == "bypassPermissions":
        problems.append(("CONFIG_INVALID", "bypassPermissions is never allowed"))

    tools = config.get("allowed_tools")
    if not isinstance(tools, list) or not tools:
        problems.append(("CONFIG_INVALID", "allowed_tools must be a non-empty list"))
    else:
        unknown = [name for name in tools if not isinstance(name, str) or not name]
        if unknown:
            problems.append(("CONFIG_INVALID", "allowed_tools contains empty entries"))
        risk = [name for name in tools if name.split("(")[0] in DENIED_BY_DEFAULT]
        if risk:
            problems.append(("LEAF_TOOL_REFUSED",
                             "leaf mode refuses tools: %s" % ", ".join(sorted(risk))))

    if config.get("leaf_mode") is not True:
        problems.append(("LEAF_MODE_REQUIRED", "leaf_mode must be true for a Worker adapter"))

    billing = config.get("billing") if isinstance(config.get("billing"), dict) else {}
    source = str(billing.get("source") or "unknown").lower()
    if source not in BILLING_SOURCES:
        problems.append(("BILLING_UNCONFIRMED", "billing.source %r is not recognized" % source))
    elif source == "unknown" or billing.get("confirmed") is not True:
        problems.append(("BILLING_UNCONFIRMED",
                         "billing source/confirmation is missing; adapter stays disabled"))
    else:
        if not billing.get("confirmed_by") or not billing.get("confirmed_at"):
            problems.append(("BILLING_UNCONFIRMED",
                             "billing confirmation needs confirmed_by and confirmed_at"))

    auth = config.get("authorization") if isinstance(config.get("authorization"), dict) else {}
    mode = str(auth.get("mode") or "bridge").lower()
    if mode not in {"bridge", "mainline", "off"}:
        problems.append(("CONFIG_INVALID", "authorization.mode must be bridge, mainline or off"))
    if mode == "off" and config.get("test_only") is not True:
        problems.append(("CONFIG_INVALID", "authorization.mode=off is only valid in test mode"))
    if auth.get("verified") is not True:
        problems.append(("AUTHORIZATION_UNCONFIRMED",
                         "authorization.verified is not true; adapter stays disabled"))
    else:
        if not (auth.get("grant_id") or auth.get("verified_by")) or not auth.get("verified_at"):
            problems.append(("AUTHORIZATION_UNCONFIRMED",
                             "authorization needs grant_id/verified_by and verified_at"))

    credential = config.get("credential_env") if isinstance(config.get("credential_env"), dict) else {}
    names = credential.get("names")
    if not isinstance(names, list):
        problems.append(("CONFIG_INVALID", "credential_env.names must be a list of names"))
    else:
        for name in names:
            if not isinstance(name, str) or not _ENV_NAME.match(name):
                problems.append(("CONFIG_INVALID",
                                 "credential_env.names entry %r is not an environment name" % name))
    if mode == "real" and names and credential.get("require_host_injection") is not True:
        problems.append(("CREDENTIAL_INJECTION_REQUIRED",
                         "real mode requires host-side credential injection"))

    env_extra = (config.get("env") or {}).get("extras") if isinstance(config.get("env"), dict) else {}
    if not isinstance(env_extra, dict):
        problems.append(("CONFIG_INVALID", "env.extras must be an object"))
    else:
        for key, value in env_extra.items():
            if not isinstance(key, str) or not _ENV_NAME.match(key):
                problems.append(("CONFIG_INVALID", "env.extras key %r is not a valid name" % key))
            if not isinstance(value, str):
                problems.append(("CONFIG_INVALID", "env.extras[%s] must be a string" % key))
            if _SECRET_KEY.search(key) or _SECRET_VALUE.search(str(value)):
                problems.append(("CONFIG_SECRET_REFUSED",
                                 "env.extras[%s] carries a credential" % key))

    session = config.get("session") if isinstance(config.get("session"), dict) else {}
    if session.get("persist") is False and session.get("fork_on_resume") is True:
        problems.append(("CONFIG_INVALID", "fork_on_resume requires persisted sessions"))

    timeout = config.get("timeout_seconds")
    if type(timeout) is not int or not (1 <= timeout <= 3600):
        problems.append(("CONFIG_INVALID", "timeout_seconds must be an int in [1, 3600]"))

    budget = config.get("budget") if isinstance(config.get("budget"), dict) else {}
    for key, low, high in (("max_model_requests", 0, 100000),
                           ("max_model_requests_per_day", 0, 100000),
                           ("max_launches", 0, 8)):
        value = budget.get(key)
        if type(value) is not int or not (low <= value <= high):
            problems.append(("CONFIG_INVALID", "budget.%s must be an int in [%d, %d]" %
                             (key, low, high)))

    schema = config.get("output_schema")
    if schema is not None and not isinstance(schema, dict):
        problems.append(("CONFIG_INVALID", "output_schema must be an object or null"))

    if mode == "real" and config.get("test_only") is True:
        # test_only is the synthetic profile; real mode needs it false.
        problems.append(("PROFILE_CONFLICT", "real mode cannot run with test_only=true"))
    if mode == "test" and config.get("test_only") is not True:
        problems.append(("PROFILE_CONFLICT", "test mode requires test_only=true"))

    return problems


def public_view(config):
    """A redacted, JSON-safe view for doctor output and evidence."""
    public = {}
    for key, value in (config or {}).items():
        if key.startswith("_"):
            continue
        if key == "credential_env":
            public[key] = {"names": list((value or {}).get("names") or []),
                           "require_host_injection": bool((value or {}).get("require_host_injection"))}
            continue
        public[key] = value
    return public


def fingerprint(config):
    body = public_view(config)
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
