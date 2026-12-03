# -*- coding: utf-8 -*-
"""Project-level MCP configuration generation.

No function here writes a global client file.  The generated server entry points
at the bundled Controller MCP (``personal/controller/mcp_server.py``) and carries
no credential.  Codex cannot consume a project file automatically, so it gets a
TOML *fragment* plus a manual apply instruction instead of a silent edit to
``%USERPROFILE%\\.codex\\config.toml``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .util import write_json_atomic, write_text_atomic

SERVER_NAME = "agenthub-controller"
SCHEMA = "agenthub.n03.mcp-generation/1"

GLOBAL_CONFIG_NAMES = {
    ".claude.json",
    "config.toml",
    "auth.json",
    ".credentials.json",
}


def default_agenthub_root() -> Path:
    configured = os.environ.get("AGENTHUB_ROOT", "").strip()
    if configured:
        return Path(configured)
    # v0.3.0: this package lives at <app_root>/agenthub_n03, so the program root
    # is its parent.  No lab/experimental path fallback and no cwd guess: an
    # installed copy must never emit a path outside its own program root.
    return Path(__file__).resolve().parents[1]


def server_spec(agenthub_root: Path) -> dict:
    root = Path(agenthub_root).resolve()
    python = root / ".venv" / "Scripts" / "python.exe"
    if not python.is_file():
        python = root / ".venv" / "bin" / "python"
    command = str(python) if python.is_file() else "python"
    server = root / "personal" / "controller" / "mcp_server.py"
    env = {"PYTHONPATH": str(root), "PYTHONUTF8": "1"}
    data_dir = os.environ.get("AGENTHUB_DATA_DIR", "").strip()
    if data_dir:
        env["AGENTHUB_DATA_DIR"] = data_dir
    return {
        "command": command,
        "args": ["-u", str(server)],
        "env": env,
        "server_file": str(server),
        "server_file_exists": server.is_file(),
        "python_exists": python.is_file(),
        "model_requests": 0,
    }


def _claude_document(spec: dict) -> dict:
    return {
        "mcpServers": {
            SERVER_NAME: {
                "type": "stdio",
                "command": spec["command"],
                "args": list(spec["args"]),
                "env": dict(spec["env"]),
            }
        }
    }


def _codex_toml(spec: dict) -> str:
    def quote(value: str) -> str:
        return json.dumps(str(value).replace("\\", "/"), ensure_ascii=False)
    env_items = ", ".join("%s = %s" % (key, quote(value))
                          for key, value in sorted(spec["env"].items()))
    args = ", ".join(quote(item) for item in spec["args"])
    return (
        "# N03 generated fragment — apply manually, do not commit into a global file.\n"
        "[mcp_servers.%s]\n"
        "command = %s\n"
        "args = [%s]\n"
        "env = { %s }\n"
        % (SERVER_NAME, quote(spec["command"]), args, env_items)
    )


def _opencode_document(spec: dict) -> dict:
    return {
        "$schema": "https://opencode.ai/config.json",
        "mcp": {
            SERVER_NAME: {
                "type": "local",
                "command": [spec["command"], *spec["args"]],
                "environment": dict(spec["env"]),
                "enabled": True,
            }
        },
    }


def _refuse_global(project_dir: Path, filename: str) -> str:
    target = (Path(project_dir) / filename).resolve()
    home = Path(os.environ.get("USERPROFILE") or Path.home()).resolve()
    codex_home = Path(os.environ.get("CODEX_HOME") or (home / ".codex")).resolve()
    claude_home = (home / ".claude").resolve()
    for protected in (codex_home, claude_home):
        try:
            target.relative_to(protected)
            return "REFUSED_GLOBAL_CONFIG_PATH"
        except ValueError:
            pass
    if target.parent == home:
        return "REFUSED_GLOBAL_CONFIG_PATH"
    return ""


def generate(client_key: str, project_dir: Path, *, agenthub_root: Path | None = None,
             merge: bool = False, dry_run: bool = False) -> dict:
    root = Path(agenthub_root) if agenthub_root else default_agenthub_root()
    # V08: refuse to emit a config without an explicit data root. The old
    # behaviour silently produced a client bound to a historical launcher
    # default directory, i.e. somebody else's projects.
    if not os.environ.get("AGENTHUB_DATA_DIR", "").strip():
        return {
            "schema": SCHEMA,
            "client": client_key,
            "project_dir": str(Path(project_dir).resolve()),
            "agenthub_root": str(root),
            "server_name": SERVER_NAME,
            "global_config_touched": False,
            "credentials_included": False,
            "model_requests": 0,
            "server_file_exists": (root / "personal" / "controller" / "mcp_server.py").is_file(),
            "status": "REFUSED",
            "reason": "DATA_ROOT_UNSET",
            "next_command": (
                '$env:AGENTHUB_DATA_DIR="D:\\AgentHub\\data"; '
                "python -m agenthub_n03 mcp generate --client %s --project-dir \"%s\""
                % (client_key, Path(project_dir).resolve())),
        }
    spec = server_spec(root)
    project = Path(project_dir).resolve()
    base = {
        "schema": SCHEMA,
        "client": client_key,
        "project_dir": str(project),
        "agenthub_root": str(root),
        "server_name": SERVER_NAME,
        "global_config_touched": False,
        "credentials_included": False,
        "model_requests": 0,
        "server_file_exists": spec["server_file_exists"],
    }
    if client_key in {"doubao", "workbuddy", "local"}:
        return {**base, "status": "UNSUPPORTED",
                "reason": "NO_VERIFIED_PROJECT_MCP_FORMAT_FOR_THIS_CLIENT"
                if client_key != "local" else "LOCAL_IS_INTERNAL"}
    if not spec["server_file_exists"]:
        return {**base, "status": "REFUSED",
                "reason": "CONTROLLER_MCP_SERVER_NOT_FOUND",
                "detail": spec["server_file"]}

    if client_key == "claude-code" or client_key == "deepseek":
        filename = ".mcp.json"
        document = _claude_document(spec)
        target = project / filename
        format_name = "claude_project_json"
    elif client_key == "codex":
        filename = "agenthub.codex.mcp.toml"
        text = _codex_toml(spec)
        target = project / filename
        return _write_text_target(base, target, text, merge=merge, dry_run=dry_run,
                                  format_name="codex_toml_fragment",
                                  apply_hint="Codex reads CODEX_HOME config; merge this "
                                             "fragment manually. The wizard never edits it.")
    elif client_key == "opencode":
        filename = "opencode.json"
        document = _opencode_document(spec)
        target = project / filename
        format_name = "opencode_json"
    else:
        return {**base, "status": "UNSUPPORTED", "reason": "UNKNOWN_CLIENT"}

    refusal = _refuse_global(project, filename)
    if refusal:
        return {**base, "status": "REFUSED", "reason": refusal}
    if not dry_run:
        project.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if not merge:
            return {**base, "status": "REFUSED",
                    "reason": "PROJECT_CONFIG_EXISTS_USE_MERGE",
                    "path": str(target),
                    "next_command": (
                        "python -m agenthub_n03 mcp generate --client %s "
                        "--project-dir \"%s\" --merge" % (client_key, project))}
        try:
            existing = json.loads(target.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {**base, "status": "REFUSED",
                    "reason": "EXISTING_CONFIG_UNREADABLE", "path": str(target)}
        if not isinstance(existing, dict):
            return {**base, "status": "REFUSED",
                    "reason": "EXISTING_CONFIG_NOT_OBJECT", "path": str(target)}
        section = "mcpServers" if format_name == "claude_project_json" else "mcp"
        servers = existing.setdefault(section, {})
        if not isinstance(servers, dict):
            return {**base, "status": "REFUSED",
                    "reason": "EXISTING_SECTION_NOT_OBJECT", "path": str(target)}
        if SERVER_NAME in servers and servers[SERVER_NAME] != document[section][SERVER_NAME]:
            return {**base, "status": "REFUSED",
                    "reason": "MCP_SERVER_CONFLICT", "path": str(target),
                    "detail": {"existing": servers[SERVER_NAME],
                               "generated": document[section][SERVER_NAME]},
                    "next_action": (
                        "the project already declares a different agenthub-controller; "
                        "delete that entry (or point AGENTHUB_ROOT at that install) and rerun with --merge")}
        servers[SERVER_NAME] = document[section][SERVER_NAME]
        document = existing
    if dry_run:
        preview = json.dumps(document, ensure_ascii=False, indent=2)
        return {**base, "status": "DRY_RUN", "format": format_name,
                "path": str(target), "content_preview": preview,
                "note": "existing content is preserved only with --merge"}
    write_json_atomic(target, document)
    return {**base, "status": "WRITTEN", "format": format_name, "path": str(target),
            "content_preview": json.dumps(document, ensure_ascii=False, indent=2),
            "apply_hint": "Project-scoped file; no global client config was changed."}


def _write_text_target(base: dict, target: Path, text: str, *, merge: bool,
                       dry_run: bool, format_name: str, apply_hint: str) -> dict:
    refusal = _refuse_global(target.parent, target.name)
    if refusal:
        return {**base, "status": "REFUSED", "reason": refusal}
    if target.exists() and not merge:
        return {**base, "status": "REFUSED", "reason": "PROJECT_CONFIG_EXISTS_USE_MERGE",
                "path": str(target)}
    if target.exists() and merge:
        try:
            if target.read_text(encoding="utf-8-sig") == text:
                return {**base, "status": "ALREADY_PRESENT", "format": format_name,
                        "path": str(target), "apply_hint": apply_hint}
        except OSError:
            pass
        return {**base, "status": "REFUSED", "reason": "TOML_FRAGMENT_MERGE_UNSUPPORTED",
                "path": str(target),
                "detail": "merge the fragment by hand; the wizard will not rewrite an existing file"}
    if dry_run:
        return {**base, "status": "DRY_RUN", "format": format_name,
                "path": str(target), "content_preview": text, "apply_hint": apply_hint}
    target.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(target, text)
    return {**base, "status": "WRITTEN", "format": format_name, "path": str(target),
            "content_preview": text, "apply_hint": apply_hint}
