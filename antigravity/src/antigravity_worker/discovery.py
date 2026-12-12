# -*- coding: utf-8 -*-
"""Read-only host discovery for Antigravity native CLI, desktop installations, models, and capabilities.

Safety contract
---------------
* Never reads token, cookie, OAuth, credential, or daemon secret files.
* Never logs or returns secret environment values (only boolean presence flags).
* Never launches a paid model completion or modifies global ``~/.gemini`` or PATH.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from antigravity_worker import bootstrap  # noqa: F401
from launch_broker.binding import sha256_file

from .models import AntigravityModelCatalog

SCHEMA = "agenthub.antigravity.discovery/2"
DEFAULT_STANDALONE_AGY = Path(__file__).resolve().parents[3] / "tools" / "agy" / "bin" / "agy.exe"

_SAFE_ENV_PRESENCE_KEYS = (
    "ANTIGRAVITY_AGENT",
    "ANTIGRAVITY_AGENTAPI_EXE",
    "ANTIGRAVITY_APP_DATA_DIR",
    "ANTIGRAVITY_CONVERSATION_ID",
    "ANTIGRAVITY_CSRF_TOKEN",
    "ANTIGRAVITY_LS_ADDRESS",
    "ANTIGRAVITY_LS_VERSION",
    "ANTIGRAVITY_PROJECT_ID",
    "ANTIGRAVITY_TRAJECTORY_ID",
)


def _read_text_short(path: Path) -> str | None:
    try:
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return None


def _run_probe_cmd(argv: list[str], *, timeout: int = 12) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
        return {
            "executed": True,
            "exit_code": proc.returncode,
            "stdout": (proc.stdout or "").strip(),
            "stderr": (proc.stderr or "").strip(),
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "executed": False,
            "exit_code": None,
            "stdout": "",
            "stderr": f"{type(exc).__name__}: {exc}",
        }


def locate_agy_cli() -> Path | None:
    """Locate standalone ``agy.exe`` without altering PATH."""
    candidates: list[Path] = []
    override = os.environ.get("AGENTHUB_AGY_EXE", "").strip()
    if override:
        candidates.append(Path(override))
    try:
        from agenthub_workers.provider_config import get_provider_override
        local_cfg = get_provider_override("antigravity-cli")
        if local_cfg.get("executable"):
            candidates.append(Path(str(local_cfg["executable"])))
    except Exception:
        pass
    # Prefer a copy bundled inside this app root before PATH / user-level install,
    # and only fall back to ancestor workspace tools/ last so a stale repo-level
    # binary does not shadow the user's official %LOCALAPPDATA%\agy\bin\agy.exe.
    candidates.append(DEFAULT_STANDALONE_AGY)
    on_path = shutil.which("agy")
    if on_path:
        candidates.append(Path(on_path))
    localappdata = os.environ.get("LOCALAPPDATA", "").strip()
    if localappdata:
        candidates.append(Path(localappdata) / "agy" / "bin" / "agy.exe")
    here = Path(__file__).resolve()
    for parent in list(here.parents)[:7]:
        candidates.append(parent / "tools" / "agy" / "bin" / "agy.exe")

    for cand in candidates:
        try:
            if cand.is_file():
                return cand.resolve()
        except OSError:
            continue
    return None


def _parse_models_stdout(stdout_text: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for raw_line in (stdout_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.lower().startswith("fetching "):
            continue
        parts = line.split("\t", 1)
        slug = parts[0].strip()
        if not slug or " " in slug:
            continue
        display = parts[1].strip() if len(parts) > 1 else slug
        family = "claude" if slug.startswith("claude") else ("gemini" if slug.startswith("gemini") else "other")
        items.append({"model_id": slug, "display_name": display, "family": family})
    return items


def _discover_installations(*, run_probes: bool) -> list[dict[str, Any]]:
    candidates: list[Path] = []
    localappdata = os.environ.get("LOCALAPPDATA")
    if localappdata:
        candidates.append(Path(localappdata) / "Programs" / "antigravity")

    agentapi_exe = os.environ.get("ANTIGRAVITY_AGENTAPI_EXE")
    if agentapi_exe:
        p = Path(agentapi_exe)
        if p.parent.name.lower() == "bin" and p.parent.parent.name.lower() == "resources":
            candidates.append(p.parent.parent.parent)

    seen: set[str] = set()
    installations: list[dict[str, Any]] = []
    for root in candidates:
        try:
            resolved = str(root.resolve())
        except OSError:
            resolved = str(root)
        key = resolved.lower()
        if key in seen or not root.is_dir():
            continue
        seen.add(key)
        ls_exe = root / "resources" / "bin" / "language_server.exe"
        app_exe = root / "Antigravity.exe"
        version_text = _read_text_short(root / "version")
        ls_sha256 = None
        ls_size = None
        if ls_exe.is_file():
            try:
                ls_sha256, ls_size = sha256_file(str(ls_exe))
            except OSError:
                pass
        stamp_info = None
        if run_probes and ls_exe.is_file():
            stamp_info = _run_probe_cmd([str(ls_exe), "-stamp"], timeout=8)
        installations.append({
            "root": resolved,
            "app_version": version_text,
            "antigravity_exe": str(app_exe) if app_exe.is_file() else None,
            "language_server_exe": str(ls_exe) if ls_exe.is_file() else None,
            "language_server_sha256": ls_sha256,
            "language_server_bytes": ls_size,
            "stamp": stamp_info,
        })
    return installations


def _probe_conversation_service(*, timeout: float = 5.0) -> dict[str, Any]:
    ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    conv_id = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
    if not ls_addr or not csrf:
        return {
            "available": False,
            "reason": "ANTIGRAVITY_LS_ADDRESS_OR_CSRF_MISSING",
            "authenticated": False,
        }
    if not conv_id:
        method = "ListConversations"
        payload = {"pageSize": 1, "includeArchived": False}
    else:
        method = "GetConversation"
        payload = {"conversationId": conv_id}
    url = f"http://{ls_addr}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
        result: dict[str, Any] = {
            "available": True,
            "authenticated": True,
            "probe_method": method,
            "http_status": 200,
        }
        if method == "GetConversation" and isinstance(body, dict):
            meta = body.get("metadata") or {}
            state = body.get("state") or {}
            result["project_id_present"] = bool(meta.get("projectId"))
            result["run_state"] = state.get("runState")
        elif method == "ListConversations" and isinstance(body, dict):
            result["conversation_count_sample"] = len(body.get("conversations") or [])
        return result
    except urllib.error.HTTPError as exc:
        return {
            "available": False,
            "authenticated": False,
            "probe_method": method,
            "http_status": exc.code,
            "reason": f"HTTP_{exc.code}",
        }
    except Exception as exc:
        return {
            "available": False,
            "authenticated": False,
            "probe_method": method,
            "reason": f"{type(exc).__name__}: {exc}",
        }


def _discover_builtin_ecosystem() -> dict[str, Any]:
    home = Path.home()
    gemini_ag = home / ".gemini" / "antigravity"
    skills_dir = gemini_ag / "builtin" / "skills"
    plugins_dir = gemini_ag / "builtin" / "plugins"
    builtin_skills = sorted(p.name for p in skills_dir.iterdir() if p.is_dir()) if skills_dir.is_dir() else []
    builtin_plugins = sorted(p.name for p in plugins_dir.iterdir() if p.is_dir()) if plugins_dir.is_dir() else []

    global_mcp_path = home / ".gemini" / "config" / "mcp_config.json"
    global_mcp_servers: list[str] = []
    if global_mcp_path.is_file():
        try:
            raw = global_mcp_path.read_text(encoding="utf-8", errors="replace").strip()
            if raw:
                doc = json.loads(raw)
                global_mcp_servers = sorted((doc.get("mcpServers") or {}).keys())
        except Exception:
            global_mcp_servers = []

    return {
        "builtin_skills": builtin_skills,
        "builtin_plugins": builtin_plugins,
        "capabilities": {
            "swarm": {
                "supported": "swarm" in builtin_plugins or "native_swarm" in builtin_skills,
                "surface": "interactive /swarm session (preview & quota-heavy)",
                "headless_cli_exposed": False,
            },
            "subagents": {
                "supported": True,
                "runtime_tools": ["define_subagent", "invoke_subagent", "send_message", "manage_subagents"],
                "builtin_types": ["self", "research", "browser", "image-generator"],
                "workspace_modes": ["inherit", "branch", "share"],
                "model_tiers": ["inherit", "flash_lite", "flash", "pro"],
            },
            "dynamic_workflows": {
                "supported": "run-workflow" in builtin_skills,
                "skill": "run-workflow",
                "primitives": ["phase", "log", "agent", "parallel", "pipeline", "call_tool", "trajectory"],
                "requires_python": ">=3.8",
            },
            "skills": {
                "supported": True,
                "discovery_locations": [".agents/skills/<name>/SKILL.md", ".agents/skills.json", "~/.gemini/config/"],
                "progressive_disclosure": True,
            },
            "project_scoped_mcp": {
                "supported": True,
                "cli_workspace_config": ".agents/mcp_config.json",
                "plugin_mechanism": "Plugin-scoped mcp_config.json registered via workspace .agents/plugins.json",
                "transports": ["stdio", "streamable_http"],
                "legacy_sse_supported": False,
                "global_mcp_servers": global_mcp_servers,
            },
        },
    }


def discover_antigravity(*, run_probes: bool = True) -> dict[str, Any]:
    """Return a read-only discovery report of Antigravity native capabilities."""
    installations = _discover_installations(run_probes=run_probes)
    agy_path = locate_agy_cli()
    cli_config_dir = Path.home() / ".gemini" / "antigravity-cli"
    agy_sha256 = None
    agy_bytes = None
    agy_version = None
    agy_models_probe = None
    discovered_models: list[dict[str, str]] = []
    if agy_path is not None:
        try:
            agy_sha256, agy_bytes = sha256_file(str(agy_path))
        except OSError:
            pass
        if run_probes:
            ver_probe = _run_probe_cmd([str(agy_path), "--version"], timeout=8)
            if ver_probe["executed"] and ver_probe["exit_code"] == 0:
                agy_version = ver_probe["stdout"].strip()
            agy_models_probe = _run_probe_cmd([str(agy_path), "models"], timeout=15)
            if agy_models_probe["executed"] and agy_models_probe["exit_code"] == 0:
                discovered_models = _parse_models_stdout(agy_models_probe["stdout"])

    agentapi_bat = Path.home() / ".gemini" / "antigravity" / "bin" / "agentapi.bat"
    agentapi_help = None
    if run_probes and agentapi_bat.is_file():
        agentapi_help = _run_probe_cmd([str(agentapi_bat), "--help"], timeout=8)

    try:
        sdk_spec = importlib.util.find_spec("google.antigravity")
    except ModuleNotFoundError:
        sdk_spec = None

    env_presence = {key: bool(os.environ.get(key)) for key in _SAFE_ENV_PRESENCE_KEYS}
    ls_probe = _probe_conversation_service() if run_probes else {"available": None, "probed": False}
    ecosystem = _discover_builtin_ecosystem()
    catalog = AntigravityModelCatalog()

    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "read_only": True,
        "credentials_read": False,
        "installations": installations,
        "interfaces": {
            "agy_cli": {
                "installed": agy_path is not None,
                "executable": str(agy_path) if agy_path else None,
                "executable_sha256": agy_sha256,
                "bytes": agy_bytes,
                "version": agy_version,
                "on_path": bool(shutil.which("agy")),
                "config_dir_exists": cli_config_dir.is_dir(),
                "status": "INSTALLED" if agy_path else "NOT_INSTALLED",
                "verified_headless_flags": [
                    "-p", "--print", "--prompt",
                    "--output-format", "text|json|stream-json",
                    "--input-format", "text|stream-json",
                    "--json-schema", "--print-timeout",
                    "--model", "--effort", "--mode", "--sandbox",
                    "--conversation", "-r", "--resume", "--continue", "-c",
                    "--settings",
                ],
                "discovered_models": discovered_models,
                "models_probe_ok": bool(agy_models_probe and agy_models_probe.get("exit_code") == 0),
            },
            "agentapi_cli": {
                "installed": agentapi_bat.is_file(),
                "executable": str(agentapi_bat) if agentapi_bat.is_file() else None,
                "subcommands": ["new-conversation", "get-conversation-metadata", "send-message"],
                "help_probe": agentapi_help,
                "requires_env": ["ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN"],
            },
            "conversation_service_http": {
                "protocol": "Connect HTTP+JSON",
                "service": "product.v1.ConversationService",
                "methods": [
                    "CreateConversation",
                    "ListConversations",
                    "GetConversation",
                    "UpdateConversation",
                    "DeleteConversation",
                ],
                "cancel_rpc_documented": False,
                "probe": ls_probe,
            },
            "python_sdk": {
                "package": "google-antigravity",
                "installed": sdk_spec is not None,
                "status": "INSTALLED" if sdk_spec is not None else "NOT_INSTALLED",
            },
        },
        "env_presence": env_presence,
        "ls_version": os.environ.get("ANTIGRAVITY_LS_VERSION") or None,
        "project_id_present": bool(os.environ.get("ANTIGRAVITY_PROJECT_ID")),
        "models": {**catalog.describe(), "discovered_live": discovered_models},
        "ecosystem": ecosystem,
    }


__all__ = ["DEFAULT_STANDALONE_AGY", "SCHEMA", "discover_antigravity", "locate_agy_cli"]
