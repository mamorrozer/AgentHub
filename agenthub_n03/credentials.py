# -*- coding: utf-8 -*-
"""Credential *presence* diagnosis without credential access.

Hard rules:

* environment variables are checked for presence only; values never enter a
  return document, log line, chat message or generated file;
* ``auth.json`` / ``.credentials.json`` are only ``stat``-ed (existence and
  size bucket), never opened;
* client settings files are either not read at all (Claude) or parsed with a
  strict allow-list of non-secret keys (Codex/OpenCode);
* the wizard never writes a real key.  It prints instructions and can emit a
  placeholder-only example file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .util import env_present, home, is_secret_key, safe_url, utc_now

CLAUDE_HOME = ".claude"
CODEX_HOME_DEFAULT = ".codex"
OPENCODE_CONFIG_CANDIDATES = (
    ".config/opencode/opencode.json",
    "AppData/Local/opencode/opencode.json",
    "AppData/Roaming/opencode/opencode.json",
)


def expand(value: str) -> str:
    text = str(value or "")
    for key in ("LOCALAPPDATA", "APPDATA", "USERPROFILE", "ProgramFiles",
                "ProgramFiles(x86)", "ProgramW6432"):
        text = text.replace("%%%s%%" % key, os.environ.get(key, ""))
        text = text.replace("%" + key + "%", os.environ.get(key, ""))
    return text


def file_state(path: Path) -> dict:
    path = Path(path)
    try:
        stat = path.stat()
    except OSError:
        return {"exists": False}
    size = stat.st_size
    bucket = "EMPTY" if size == 0 else ("SMALL" if size < 4096 else "NORMAL")
    return {
        "exists": True,
        "size_bucket": bucket,
        "mtime": __import__("datetime").datetime.fromtimestamp(
            stat.st_mtime, __import__("datetime").timezone.utc).isoformat(timespec="seconds"),
    }


def claude_paths() -> dict:
    root = home() / CLAUDE_HOME
    return {
        "credentials": root / ".credentials.json",
        "settings": root / "settings.json",
        "config": root / "config.json",
    }


def codex_home() -> Path:
    custom = os.environ.get("CODEX_HOME", "").strip()
    return Path(custom) if custom else home() / CODEX_HOME_DEFAULT


def codex_paths() -> dict:
    root = codex_home()
    return {"home": root, "auth": root / "auth.json", "config": root / "config.toml"}


def opencode_paths() -> list[Path]:
    return [home() / item for item in OPENCODE_CONFIG_CANDIDATES]


def _toml_load(path: Path) -> dict:
    try:
        import tomllib
        with Path(path).open("rb") as stream:
            document = tomllib.load(stream)
        return document if isinstance(document, dict) else {}
    except (OSError, ValueError, ImportError):
        return {}


def codex_config_summary() -> dict:
    """Whitelisted, non-secret view of Codex config.toml."""
    path = codex_paths()["config"]
    document = _toml_load(path)
    summary = {
        "exists": path.is_file(),
        "model_provider": str(document.get("model_provider") or ""),
        "preferred_auth_method": str(document.get("preferred_auth_method") or ""),
        "providers": {},
    }
    providers = document.get("model_providers")
    if isinstance(providers, dict):
        for name, entry in providers.items():
            if not isinstance(entry, dict):
                continue
            item = {"base_url": safe_url(entry.get("base_url") or "")}
            env_key = entry.get("env_key")
            if isinstance(env_key, str) and env_key and not is_secret_key(env_key):
                item["env_key_name"] = env_key
            summary["providers"][str(name)] = item
    return summary


def opencode_config_summary() -> dict:
    summary = {"path": "", "exists": False, "providers": [], "model": ""}
    for path in opencode_paths():
        if not path.is_file():
            continue
        summary["path"] = str(path)
        summary["exists"] = True
        try:
            document = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            summary["parse_error"] = "OPENCODE_CONFIG_UNREADABLE"
            return summary
        if not isinstance(document, dict):
            return summary
        summary["model"] = str(document.get("model") or "")[:120]
        provider = document.get("provider")
        if isinstance(provider, dict):
            summary["providers"] = sorted(str(name) for name in provider.keys())
        return summary
    return summary


def _base_host(value: str) -> str:
    text = str(value or "").strip().lower()
    for prefix in ("https://", "http://"):
        if text.startswith(prefix):
            text = text[len(prefix):]
    return text.split("/", 1)[0]


def _env_flag(name: str) -> bool:
    return env_present(name)


def claude_provider(*, allow_deepseek: bool = True) -> dict:
    base = os.environ.get("ANTHROPIC_BASE_URL", "")
    api_key = _env_flag("ANTHROPIC_API_KEY")
    credentials = file_state(claude_paths()["credentials"])
    settings = file_state(claude_paths()["settings"])
    host = _base_host(base)
    if base and "deepseek" in host:
        provider = "deepseek_third_party"
    elif api_key:
        provider = "anthropic_api"
    elif credentials.get("exists"):
        provider = "anthropic_oauth"
    elif base:
        provider = "third_party_gateway"
    else:
        provider = "unknown"
    if provider in {"anthropic_oauth", "anthropic_api", "deepseek_third_party",
                    "third_party_gateway"}:
        state = "PRESENT_UNVERIFIED"
    elif settings.get("exists"):
        state = "UNKNOWN_SETTINGS_PRESENT"
    else:
        state = "MISSING"
    warnings = []
    if provider == "third_party_gateway" and not allow_deepseek:
        warnings.append("THIRD_PARTY_GATEWAY_NOT_ALLOWED_FOR_THIS_PROFILE")
    if settings.get("exists") and provider == "unknown":
        warnings.append("SETTINGS_FILE_PRESENT_BUT_NOT_READ")
    return {
        "provider_type": provider,
        "base_host": host,
        "state": state,
        "billing": "unknown" if provider in {"third_party_gateway", "deepseek_third_party", "unknown"}
        else ("subscription" if provider == "anthropic_oauth" else "user_api_key"),
        "checks": {
            "ANTHROPIC_BASE_URL": bool(base),
            "ANTHROPIC_API_KEY": api_key,
            "credentials_file": credentials,
            "settings_file": settings,
        },
        "warnings": warnings,
        "values_read": False,
    }


def deepseek_credential() -> dict:
    base = os.environ.get("ANTHROPIC_BASE_URL", "")
    token = _env_flag("ANTHROPIC_AUTH_TOKEN") or _env_flag("ANTHROPIC_API_KEY")
    host = _base_host(base)
    missing = []
    if not base:
        missing.append("ANTHROPIC_BASE_URL")
    if not token:
        missing.append("ANTHROPIC_AUTH_TOKEN")
    wrong_host = bool(base) and "deepseek" not in host
    state = "PRESENT_UNVERIFIED" if not missing and not wrong_host else "MISSING"
    warnings = []
    if wrong_host:
        warnings.append("DEEPSEEK_BASE_URL_MISMATCH")
    return {
        "provider_type": "deepseek_third_party",
        "base_host": host,
        "state": state,
        "missing": missing,
        "billing": "provider_account",
        "checks": {
            "ANTHROPIC_BASE_URL": bool(base),
            "ANTHROPIC_AUTH_TOKEN": _env_flag("ANTHROPIC_AUTH_TOKEN"),
            "ANTHROPIC_API_KEY": _env_flag("ANTHROPIC_API_KEY"),
        },
        "warnings": warnings,
        "values_read": False,
    }


def codex_provider() -> dict:
    config = codex_config_summary()
    auth = file_state(codex_paths()["auth"])
    openai_key = _env_flag("OPENAI_API_KEY")
    base_env = os.environ.get("OPENAI_BASE_URL", "")
    base_host = _base_host(base_env)
    third_party = False
    reason = ""
    for name, item in (config.get("providers") or {}).items():
        host = _base_host(item.get("base_url", ""))
        if host and host not in {"api.openai.com", "chatgpt.com", "openai.com"}:
            third_party = True
            reason = "THIRD_PARTY_PROVIDER_CONFIGURED:%s" % name
            break
    model_provider = str(config.get("model_provider") or "")
    if model_provider and model_provider.lower() not in {"openai", "chatgpt"}:
        third_party = True
        reason = reason or "MODEL_PROVIDER_NOT_OPENAI:%s" % model_provider
    if base_env and "openai.com" not in base_host and "chatgpt.com" not in base_host:
        third_party = True
        reason = reason or "OPENAI_BASE_URL_NOT_OFFICIAL"
    if third_party:
        provider = "codex_third_party"
        billing = "unknown"
        state = "PRESENT_UNVERIFIED" if (auth.get("exists") or openai_key) else "MISSING"
    elif openai_key:
        provider = "openai_api"
        billing = "user_api_key"
        state = "PRESENT_UNVERIFIED"
    elif auth.get("exists"):
        preferred = config.get("preferred_auth_method", "").lower()
        if preferred == "chatgpt":
            provider = "chatgpt_oauth"
            billing = "chatgpt_subscription"
            state = "PRESENT_UNVERIFIED"
        elif preferred in {"apikey", "api_key", "api-key"}:
            provider = "openai_api"
            billing = "user_api_key"
            state = "PRESENT_UNVERIFIED"
        else:
            provider = "codex_auth_unresolved"
            billing = "unknown"
            state = "PRESENT_UNVERIFIED"
            reason = "CODEX_AUTH_METHOD_NOT_DECLARED"
    else:
        provider = "unauthenticated"
        billing = "none"
        state = "MISSING"
        reason = "NO_CODEX_AUTH_FILE_OR_OPENAI_API_KEY"
    return {
        "provider_type": provider,
        "base_host": base_host,
        "state": state,
        "billing": billing,
        "billing_reason": reason,
        "checks": {
            "OPENAI_API_KEY": openai_key,
            "OPENAI_BASE_URL": bool(base_env),
            "auth_file": auth,
            "config_file": file_state(codex_paths()["config"]),
        },
        "config_summary": config,
        "warnings": ["CODEX_BILLING_SOURCE_UNKNOWN"] if billing == "unknown" else [],
        "values_read": False,
    }


def doubao_provider() -> dict:
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "doubao_cli" / "app" / "current" / "doubao.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Doubao" / "Doubao.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Doubao" / "Doubao.exe",
    ]
    installed = next((path for path in candidates if path.is_file()), None)
    appdata = Path(os.environ.get("APPDATA", "")) / "Doubao"
    return {
        "provider_type": "bytedance_official",
        "state": "APP_PRESENT_LOGIN_UNVERIFIED" if installed else "MISSING",
        "billing": "app_subscription_or_account",
        "checks": {
            "app_executable": {"exists": bool(installed),
                               "path": str(installed) if installed else ""},
            "roaming_appdata": file_state(appdata),
        },
        "values_read": False,
    }


def workbuddy_provider() -> dict:
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "WorkBuddy" / "WorkBuddy.exe",
        Path(os.environ.get("ProgramFiles", "")) / "WorkBuddy" / "WorkBuddy.exe",
    ]
    installed = next((path for path in candidates if path.is_file()), None)
    return {
        "provider_type": "workbuddy_manual",
        "state": "APP_PRESENT_MANUAL_ONLY" if installed else "MISSING",
        "billing": "manual",
        "checks": {"app_executable": {"exists": bool(installed),
                                     "path": str(installed) if installed else ""}},
        "values_read": False,
    }


def opencode_provider() -> dict:
    summary = opencode_config_summary()
    if summary.get("exists") and not summary.get("parse_error"):
        provider = "opencode_configured" if summary.get("providers") else "opencode_unknown"
        state = "CONFIG_PRESENT_UNVERIFIED"
    else:
        provider = "opencode_unknown"
        state = "MISSING"
    return {
        "provider_type": provider,
        "state": state,
        "billing": "provider_config_unknown",
        "checks": {"config": summary},
        "values_read": False,
    }


def local_provider() -> dict:
    return {
        "provider_type": "local_deterministic",
        "state": "NOT_REQUIRED",
        "billing": "none",
        "checks": {},
        "values_read": False,
    }


PROVIDERS = {
    "claude-code": claude_provider,
    "deepseek": deepseek_credential,
    "codex": codex_provider,
    "doubao": doubao_provider,
    "workbuddy": workbuddy_provider,
    "opencode": opencode_provider,
    "local": local_provider,
}


def diagnose(client_key: str) -> dict:
    func = PROVIDERS.get(client_key)
    document = func() if func else {"provider_type": "unknown", "state": "MISSING",
                                    "values_read": False}
    document["client"] = client_key
    document["generated_at"] = utc_now()
    return document


def guidance(client_key: str) -> dict:
    """Local-only steps.  No command contains a real key or asks the user to
    paste one into the wizard."""
    common = {
        "storage_policy": [
            "Keep the key in the local OS credential store or a user-scope environment variable.",
            "Never commit it to the project, a .env file, a log, a chat message or a release zip.",
            "The wizard only reports whether a name is present; it never prints the value.",
        ]
    }
    if client_key == "deepseek":
        return {
            "client": "deepseek",
            "title": "为 DeepSeek Host 配置本机凭据",
            "required_env": [
                {"name": "ANTHROPIC_BASE_URL",
                 "value_hint": "https://api.deepseek.com/anthropic",
                 "secret": False},
                {"name": "ANTHROPIC_AUTH_TOKEN",
                 "value_hint": "<your DeepSeek API key>",
                 "secret": True},
            ],
            "steps": [
                "In the DeepSeek console create an API key; do not paste it into this chat.",
                "Set it locally without shell history: Win+R -> sysdm.cpl -> Advanced -> Environment Variables -> New (User).",
                "  Name: ANTHROPIC_AUTH_TOKEN   Value: the key (the field is masked).",
                "  Name: ANTHROPIC_BASE_URL     Value: https://api.deepseek.com/anthropic",
                "Open a new terminal and run: python -m agenthub_n03 credentials check --client deepseek",
                "When the check reports PRESENT_UNVERIFIED, start the host with: claude",
            ],
            "alternative": "For a one-off session, set $env:ANTHROPIC_BASE_URL and $env:ANTHROPIC_AUTH_TOKEN in that terminal only; they disappear when the terminal closes.",
            "never": [
                "Do not write the token into the project directory or a generated MCP file.",
                "Do not put it in this wizard's JSON output or a test fixture.",
                "Do not use ANTHROPIC_API_KEY for a DeepSeek endpoint unless the provider explicitly accepts that name.",
            ],
            **common,
        }
    if client_key == "claude-code":
        return {
            "client": "claude-code",
            "title": "Claude Code 登录或 API 凭据",
            "required_env": [{"name": "ANTHROPIC_API_KEY", "value_hint": "<official Anthropic key>",
                              "secret": True, "optional": True}],
            "steps": [
                "Preferred: run `claude` and complete the browser login (OAuth).",
                "API-key route: set ANTHROPIC_API_KEY in the user environment, then open a new terminal.",
                "Run: python -m agenthub_n03 credentials check --client claude-code",
            ],
            "never": ["Do not copy .credentials.json into the project or a release package."],
            **common,
        }
    if client_key == "codex":
        return {
            "client": "codex",
            "title": "Codex 认证与计费来源确认",
            "required_env": [{"name": "OPENAI_API_KEY", "value_hint": "<official OpenAI key>",
                              "secret": True, "optional": True}],
            "steps": [
                "ChatGPT subscription route: run `codex login` and complete the browser flow.",
                "Official API route: set OPENAI_API_KEY in the user environment.",
                "If a third-party base URL or model_providers entry is configured, confirm who bills the tokens before any run.",
                "Run: python -m agenthub_n03 credentials check --client codex",
                "Codex is not auto-started while its billing source is unknown.",
            ],
            "never": ["Do not edit the global ~/.codex/config.toml from this wizard.",
                      "Do not commit auth.json."],
            **common,
        }
    if client_key == "doubao":
        return {
            "client": "doubao",
            "title": "豆包客户端登录",
            "required_env": [],
            "steps": [
                "Sign in inside the Doubao desktop app.",
                "The CLI file-write capability remains unverified and its gate stays closed.",
            ],
            "never": ["Do not treat an app login as a verified headless CLI credential."],
            **common,
        }
    if client_key == "workbuddy":
        return {
            "client": "workbuddy",
            "title": "WorkBuddy 人工交接",
            "required_env": [],
            "steps": [
                "Sign in inside WorkBuddy.",
                "Use it only through an explicit manual handoff card; there is no verified headless path.",
            ],
            "never": ["Do not automate GUI input through this wizard."],
            **common,
        }
    if client_key == "opencode":
        return {
            "client": "opencode",
            "title": "OpenCode provider 配置",
            "required_env": [],
            "steps": [
                "Configure the provider inside OpenCode itself (interactive auth).",
                "Run: python -m agenthub_n03 credentials check --client opencode",
                "K03 still marks this client COOLDOWN; selection will not auto-spend free quota.",
            ],
            "never": ["Do not paste provider keys into opencode.json inside this project."],
            **common,
        }
    return {
        "client": "local",
        "title": "Local 无需凭据",
        "required_env": [],
        "steps": ["Local is deterministic and needs no account."],
        "never": [],
        **common,
    }
