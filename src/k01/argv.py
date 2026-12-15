"""Exact argv and isolation-file construction for Claude Code CLI.

Only flags that the local binary actually supports (verified by
:mod:`k01.discovery`) are used.  No credential value appears here; the only
credential-related field is a list of environment-variable *names* handed to
the Host broker.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                     r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class RequestError(ValueError):
    def __init__(self, code, detail):
        super().__init__("%s: %s" % (code, detail))
        self.code = code
        self.detail = detail


def new_session_id():
    return str(uuid.uuid4())


def validate_session_id(value):
    if not isinstance(value, str) or not UUID_RE.match(value):
        raise RequestError("SESSION_ID_INVALID", "session id must be a UUID")
    return value


def write_atomic(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    temp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(temp, path)
    return path


def build_settings_document(config):
    isolation = config.get("settings_isolation") or {}
    write_policy = config.get("write_policy") or {}
    deny = []
    for pattern in write_policy.get("deny") or []:
        deny.append("Read(./%s)" % str(pattern).replace("**", "**"))
        deny.append("Edit(./%s)" % str(pattern).replace("**", "**"))
        deny.append("Write(./%s)" % str(pattern).replace("**", "**"))
    if "Bash" not in (config.get("allowed_tools") or []):
        deny.append("Bash(*)")
    document = {
        "permissions": {
            "defaultMode": config.get("permission_mode", "acceptEdits"),
            "deny": sorted(set(deny)),
            "additionalDirectories": list(write_policy.get("allow_add_dirs") or []),
        },
        "enableAllProjectMcpServers": False,
        "disableAllHooks": True,
    }
    extra = isolation.get("extra_settings")
    if isinstance(extra, dict):
        for key, value in extra.items():
            if key == "permissions" and isinstance(value, dict):
                document["permissions"].update(value)
            else:
                document[key] = value
    return document


def prepare_isolation_files(config, run_root):
    root = Path(run_root) / "k01"
    settings_path = root / "settings.json"
    mcp_path = root / "mcp-empty.json"
    write_atomic(settings_path,
                 json.dumps(build_settings_document(config), ensure_ascii=False,
                            indent=2, sort_keys=True) + "\n")
    write_atomic(mcp_path, json.dumps({"mcpServers": {}}, indent=2) + "\n")
    return {"settings": str(settings_path), "mcp_config": str(mcp_path),
            "settings_sha256": __import__("hashlib").sha256(
                settings_path.read_bytes()).hexdigest()}


def _flag_supported(discovery, name):
    return bool((discovery or {}).get("flags", {}).get("--" + name.lstrip("-")))


def build_claude_argv(config, task, work_dir, session_id, *, run_root,
                      discovery, leaf_prompt, is_resume):
    """Build the exact argv.  Any unsupported requirement fails closed."""
    executable = config.get("executable")
    if not isinstance(executable, str) or not executable:
        raise RequestError("CLIENT_NOT_AVAILABLE", "executable is not configured")
    prefix = [str(item) for item in (config.get("argv_prefix") or [])]
    model = config.get("model")
    if not model:
        raise RequestError("MODEL_REQUIRED", "an explicit model is required")
    if not UUID_RE.match(str(session_id or "")):
        raise RequestError("SESSION_ID_INVALID", "session id must be a UUID")

    permission_mode = config.get("permission_mode")
    if permission_mode == "bypassPermissions":
        raise RequestError("CONFIG_INVALID", "bypassPermissions is never allowed")

    tools = [str(name) for name in (config.get("allowed_tools") or [])]
    if not tools:
        raise RequestError("CONFIG_INVALID", "allowed_tools cannot be empty")
    disallowed = [str(name) for name in (config.get("disallowed_tools") or [])]

    files = prepare_isolation_files(config, run_root)
    argv = [str(executable)] + prefix
    argv += ["--output-format", "stream-json", "--verbose"]

    include_partial = config.get("include_partial_messages") is True
    if include_partial:
        if not _flag_supported(discovery, "include-partial-messages"):
            raise RequestError("CLI_CAPABILITY_MISMATCH",
                               "binary does not support --include-partial-messages")
        argv.append("--include-partial-messages")

    argv += ["--model", str(model)]
    argv += ["--permission-mode", str(permission_mode)]
    argv += ["--tools", ",".join(tools)]
    argv += ["--allowedTools", ",".join(tools)]
    if disallowed:
        argv += ["--disallowedTools", ",".join(disallowed)]

    schema = config.get("output_schema")
    if isinstance(schema, dict):
        if not _flag_supported(discovery, "json-schema"):
            raise RequestError("CLI_CAPABILITY_MISMATCH",
                               "binary does not support --json-schema")
        argv += ["--json-schema", json.dumps(schema, ensure_ascii=False,
                                             separators=(",", ":"))]

    argv += ["--append-system-prompt", leaf_prompt]
    argv += ["--settings", files["settings"]]

    sources = (config.get("settings_isolation") or {}).get("setting_sources")
    if sources:
        if not _flag_supported(discovery, "setting-sources"):
            raise RequestError("CLI_CAPABILITY_MISMATCH",
                               "binary does not support --setting-sources")
        argv += ["--setting-sources", ",".join(str(item) for item in sources)]

    if (config.get("settings_isolation") or {}).get("strict_mcp_config", True):
        if not _flag_supported(discovery, "strict-mcp-config"):
            raise RequestError("CLI_CAPABILITY_MISMATCH",
                               "binary does not support --strict-mcp-config")
        argv += ["--strict-mcp-config", "--mcp-config", files["mcp_config"]]

    session = config.get("session") or {}
    if session.get("persist") is False:
        if not _flag_supported(discovery, "no-session-persistence"):
            raise RequestError("CLI_CAPABILITY_MISMATCH",
                               "binary does not support --no-session-persistence")
        argv.append("--no-session-persistence")
    if is_resume:
        argv += ["--resume", str(session_id)]
        if session.get("fork_on_resume") is True:
            argv.append("--fork-session")
    else:
        argv += ["--session-id", str(session_id)]

    effort = config.get("effort")
    if effort:
        if not _flag_supported(discovery, "effort"):
            raise RequestError("CLI_CAPABILITY_MISMATCH", "binary does not support --effort")
        argv += ["--effort", str(effort)]

    max_budget = config.get("max_budget_usd")
    if max_budget is not None:
        if not _flag_supported(discovery, "max-budget-usd"):
            raise RequestError("CLI_CAPABILITY_MISMATCH",
                               "binary does not support --max-budget-usd")
        if not isinstance(max_budget, (int, float)) or max_budget <= 0:
            raise RequestError("CONFIG_INVALID", "max_budget_usd must be a positive number")
        argv += ["--max-budget-usd", str(max_budget)]

    fallback = config.get("fallback_model")
    if fallback:
        if not _flag_supported(discovery, "fallback-model"):
            raise RequestError("CLI_CAPABILITY_MISMATCH",
                               "binary does not support --fallback-model")
        argv += ["--fallback-model", str(fallback)]

    # ``--max-turns`` is not advertised by Claude Code 2.1.140.  Never invent it:
    # wall-clock timeout plus result subtype checks remain the enforcement.
    if config.get("max_turns") is not None:
        if not _flag_supported(discovery, "max-turns"):
            raise RequestError("CLI_CAPABILITY_MISMATCH",
                               "binary does not support --max-turns; use timeout_seconds")

    argv += ["-p", str(task.get("prompt") or "")]
    return argv, files
