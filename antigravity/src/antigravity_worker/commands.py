# -*- coding: utf-8 -*-
"""Data-only command and environment builders for Antigravity native CLI & agentapi.

Safety contract
---------------
* Pure data builders: never spawn processes.
* Never emit ``--dangerously-skip-permissions``, ``--auto``, ``--yolo``, or
  ``--no-sandbox``.
* Collapse control characters (newlines/tabs) in prompt strings so the frozen
  TASK27 ``launch_broker.binding.validate_argv`` check accepts every argv token.
* Never allow credential-shaped keys (including ``ANTIGRAVITY_CSRF_TOKEN``) into
  broker environment dicts.
"""
from __future__ import annotations

import json
import re
from typing import Any

from antigravity_worker import bootstrap  # noqa: F401
from agenthub_workers.commands import build_environment

from .models import resolve_model_config

_FORBIDDEN_FLAGS = frozenset({
    "--dangerously-skip-permissions",
    "--auto",
    "--yolo",
    "--no-sandbox",
})
_VALID_MODES = frozenset({"accept-edits", "plan"})
_CONTROL_WS = re.compile(r"[\r\n\t\x00]+")


def sanitize_single_line_prompt(prompt: str) -> str:
    """Normalize prompt text to a single line safe for TASK27 ``validate_argv``."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("INPUT_INVALID: prompt must be a non-empty string")
    collapsed = _CONTROL_WS.sub(" ", prompt).strip()
    if len(collapsed) > 4000:
        raise ValueError("INPUT_INVALID: prompt exceeds 4000 chars for argv binding")
    return collapsed


def _validate_prefix(prefix: Any) -> list[str]:
    out = [str(item) for item in (prefix or [])]
    for item in out:
        if item in _FORBIDDEN_FLAGS:
            raise ValueError(f"PERMISSION_BYPASS_FORBIDDEN: flag {item!r} is disallowed")
        if item.startswith("--mode="):
            mode_val = item.split("=", 1)[1]
            if mode_val not in _VALID_MODES:
                raise ValueError(f"PERMISSION_BYPASS_FORBIDDEN: mode {mode_val!r} is disallowed")
    return out


_EFFORT_SUFFIXES = ("-none", "-low", "-medium", "-high", "-xhigh", "-max")


def build_agy_cli_argv(
    config: dict[str, Any],
    *,
    cwd: Any,
    prompt: str,
    session_id: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    mode: str | None = None,
    json_schema: str | dict[str, Any] | None = None,
    print_timeout: str | None = None,
    sandbox: bool | None = None,
) -> list[str]:
    """Build verified headless ``agy.exe`` v1.5.x argv."""
    exe = str(config["executable"])
    prefix = _validate_prefix(config.get("argv_prefix"))
    resolved_model = resolve_model_config(
        config,
        {"model": model, "effort": effort} if (model or effort) else None,
    )
    output_format = str(config.get("output_format", "stream-json"))
    if output_format not in {"text", "json", "stream-json"}:
        raise ValueError(f"INPUT_INVALID: unsupported output_format {output_format!r}")

    effective_mode = mode if mode is not None else config.get("mode")
    if effective_mode is not None:
        effective_mode = str(effective_mode).strip()
        if effective_mode == "auto":
            raise ValueError("PERMISSION_BYPASS_FORBIDDEN: mode 'auto' is disallowed; use accept-edits or plan")
        if effective_mode and effective_mode not in _VALID_MODES:
            raise ValueError(f"INPUT_INVALID: unsupported mode {effective_mode!r}")

    argv = [exe] + prefix
    if session_id:
        argv += ["--conversation", str(session_id)]
    model_id = resolved_model["model_id"]
    argv += ["--model", model_id]
    has_embedded_effort = any(model_id.lower().endswith(sfx) for sfx in _EFFORT_SUFFIXES)
    if resolved_model.get("effort") and resolved_model.get("supports_effort") and not has_embedded_effort:
        argv += ["--effort", resolved_model["effort"]]
    if effective_mode:
        argv += ["--mode", effective_mode]
    if sandbox if sandbox is not None else bool(config.get("sandbox", False)):
        argv.append("--sandbox")
    effective_timeout = print_timeout if print_timeout is not None else config.get("print_timeout")
    if effective_timeout:
        argv += ["--print-timeout", str(effective_timeout)]
    effective_schema = json_schema if json_schema is not None else config.get("json_schema")
    if effective_schema:
        schema_str = json.dumps(effective_schema, separators=(",", ":")) if isinstance(effective_schema, dict) else str(effective_schema)
        argv += ["--json-schema", sanitize_single_line_prompt(schema_str)]

    session_settings = config.get("session_settings")
    if isinstance(session_settings, dict) and session_settings:
        argv += ["--settings", json.dumps(session_settings, separators=(",", ":"))]

    argv += [
        "--output-format", output_format,
        "-p", sanitize_single_line_prompt(prompt),
    ]
    return argv


def build_agentapi_new_conversation_argv(
    config: dict[str, Any],
    *,
    prompt: str,
    model: str | None = None,
    title: str | None = None,
    profile: str | None = None,
) -> list[str]:
    """Build ``language_server.exe agentapi new-conversation ...`` argv."""
    exe = str(config.get("language_server_executable") or config["executable"])
    prefix = _validate_prefix(config.get("argv_prefix"))
    resolved_model = resolve_model_config(config, {"model": model} if model else None)
    argv = [exe] + prefix + [
        "agentapi",
        "new-conversation",
        f"--model={resolved_model['model_id']}",
    ]
    if title:
        argv.append(f"--title={sanitize_single_line_prompt(str(title))}")
    if profile:
        argv.append(f"--profile={sanitize_single_line_prompt(str(profile))}")
    argv.append(sanitize_single_line_prompt(prompt))
    return argv


def build_agentapi_metadata_argv(
    config: dict[str, Any],
    *,
    conversation_id: str,
) -> list[str]:
    """Build ``language_server.exe agentapi get-conversation-metadata <id>`` argv."""
    if not isinstance(conversation_id, str) or not conversation_id.strip():
        raise ValueError("INPUT_INVALID: conversation_id is required")
    exe = str(config.get("language_server_executable") or config["executable"])
    return [exe, "agentapi", "get-conversation-metadata", conversation_id.strip()]


def build_antigravity_environment(
    config: dict[str, Any],
    *,
    test_only: bool = False,
) -> dict[str, str]:
    """Delegate env construction to ``agenthub_workers.commands.build_environment``."""
    for key in config.get("env_allowlist", []):
        if "CSRF" in str(key).upper() or "TOKEN" in str(key).upper():
            raise ValueError(f"SENSITIVE_ENV_FORBIDDEN: {key!r} cannot be placed in broker env")
    return build_environment(config, test_only=test_only)


__all__ = [
    "build_agentapi_metadata_argv",
    "build_agentapi_new_conversation_argv",
    "build_agy_cli_argv",
    "build_antigravity_environment",
    "sanitize_single_line_prompt",
]
