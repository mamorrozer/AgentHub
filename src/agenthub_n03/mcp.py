# -*- coding: utf-8 -*-
"""Project-level MCP configuration generation (AE05 multi-client extension).

No function here writes a global client file.  The generated server entry points
at the bundled Controller MCP (``personal/controller/mcp_server.py``) and carries
no credential.

AE05 changes, all inside this single mechanism:
  * one declarative registry (``CLIENTS``) instead of per-client branches;
  * project-scoped templates for Claude Code, Gemini CLI, Antigravity, OpenCode;
  * OpenCode emitted in the current V2 ``mcp.servers`` shape, with a legacy V1
    escape hatch because a V1 file stops being read by V2;
  * Codex disabled by policy in this task (fragment only, explicit opt-in);
  * WorkBuddy reported as MANUAL_TEMPLATE_ONLY with a concrete reason;
  * DeepSeek reclassified as a model/API provider, not an MCP host;
  * paired ``verify`` / ``diagnose`` / ``remove`` operations next to ``generate``.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from .util import write_json_atomic, write_text_atomic

SERVER_NAME = "agenthub-controller"
SCHEMA = "agenthub.n03.mcp-generation/1"
REGISTRY_SCHEMA = "agenthub.n03.client-registry/1"

# AE05 minimal exposure: the generated config turns on the server's read-only
# profile, so execution-capable tools are not listed or callable. These lists
# also let clients with native per-tool filters enforce the same boundary.
READ_ONLY_TOOLS = (
    "agenthub_list_projects",
    "agenthub_read_project",
    "agenthub_get_status",
    "agenthub_get_artifacts",
    "agenthub_summarize",
    "agenthub_sessions",
    "agenthub_memory_handoff",
    "agenthub_client_capabilities",
    "agenthub_project_locate",
    "agenthub_project_identity",
    "agenthub_get_status_batch",
    "agenthub_read_memory",
    "agenthub_get_execution_evidence",
)
WRITE_TOOLS = (
    "agenthub_create_task",
    "agenthub_dispatch_batch",
    "agenthub_cancel",
    "agenthub_resume",
    "agenthub_reconcile",
    "agenthub_project_init",
    "agenthub_project_register",
    "agenthub_project_migrate",
)

GLOBAL_CONFIG_NAMES = {
    ".claude.json",
    "config.toml",
    "auth.json",
    ".credentials.json",
}

# --- AE05 client registry -----------------------------------------------------
# kind: model / chat product / CLI client / MCP host / API.
# generator: what ``mcp generate`` does for this client, not what the client can do.
CLIENTS: dict[str, dict] = {
    "claude-code": {
        "label": "Claude Code",
        "vendor": "Anthropic",
        "kind": "CLI client + MCP host",
        "transport": "stdio",
        "format": "claude_project_json",
        "file": ".mcp.json",
        "scope": "project",
        "generator": "WRITE_PROJECT_FILE",
        "official": "https://code.claude.com/docs/en/mcp-quickstart",
        "evidence_kind": "OFFICIAL_DOC_READ",
        "notes": ("Project scope is .mcp.json at the project root; Claude Code reads it at "
                  "session start and asks for approval. Local/user scope lives in "
                  "~/.claude.json and is never written here. Generated env sets "
                  "AGENTHUB_MCP_PROFILE=readonly, so only the 13 read-only tools are exposed."),
    },
    "gemini": {
        "label": "Gemini CLI",
        "vendor": "Google",
        "kind": "CLI client + MCP host",
        "transport": "stdio",
        "format": "settings_json",
        "file": ".gemini/settings.json",
        "scope": "project",
        "generator": "WRITE_PROJECT_FILE",
        "official": "https://geminicli.com/docs/get-started/configuration/",
        "evidence_kind": "OFFICIAL_DOC_SNIPPET",
        "notes": ("Global is ~/.gemini/settings.json; the project-specific "
                  ".gemini/settings.json carries the same mcpServers block. Fields used: "
                  "command/args/env/cwd. In the read-only profile the entry also sets "
                  "includeTools to the 13 read-only tool names (native allowlist)."),
    },
    "antigravity": {
        "label": "Antigravity (IDE / CLI / 2.0)",
        "vendor": "Google",
        "kind": "IDE + CLI client + MCP host",
        "transport": "stdio",
        "format": "mcp_config_json",
        "file": ".agents/mcp_config.json",
        "scope": "workspace",
        "generator": "WRITE_PROJECT_FILE",
        "official": "https://antigravity.google/docs/mcp",
        "evidence_kind": "OFFICIAL_DOC_SNIPPET",
        "notes": ("Workspace config is <workspace>/.agents/mcp_config.json; the global copy is "
                  "~/.gemini/config/mcp_config.json. The product's own "
                  "mcp_server.write_project_mcp_config writes the same file. In the read-only "
                  "profile the entry also sets disabledTools to the 8 execution tools."),
    },
    "opencode": {
        "label": "OpenCode",
        "vendor": "OpenCode (sst)",
        "kind": "CLI client + MCP host",
        "transport": "stdio",
        "format": "opencode_json",
        "file": "opencode.json",
        "scope": "project",
        "generator": "WRITE_PROJECT_FILE",
        "official": "https://opencode.ai/docs/mcp-servers/",
        "evidence_kind": "OFFICIAL_DOC_READ",
        "notes": ("V2 nests servers under mcp.servers and uses 'disabled', not 'enabled'. "
                  "A V1 file (name directly under mcp) stops being read by V2. This server "
                  "predates the 2026-07-28 revision, so 'protocol': 'legacy' avoids the "
                  "failed server/discover probe on every start. 'codemode': false exposes the "
                  "tools directly; the server still enforces AGENTHUB_MCP_PROFILE=readonly."),
    },
    "codex": {
        "label": "Codex",
        "vendor": "OpenAI",
        "kind": "CLI client + MCP host",
        "transport": "stdio",
        "format": "codex_toml_fragment",
        "file": "agenthub.codex.mcp.toml",
        "scope": "fragment (user CODEX_HOME or trusted .codex/config.toml)",
        "generator": "DISABLED_BY_POLICY",
        "official": "",
        "evidence_kind": "SEARCH_SNIPPET_ONLY",
        "notes": ("Disabled for AE05: no Codex process is started or called. Codex reads "
                  "[mcp_servers.*] from ~/.codex/config.toml, or .codex/config.toml in a "
                  "trusted project. Generation requires --allow-codex and stays a fragment."),
    },
    "workbuddy": {
        "label": "WorkBuddy",
        "vendor": "Tencent",
        "kind": "chat product + in-app MCP host",
        "transport": "stdio / sse / http",
        "format": "workbuddy_mcp_json",
        "file": ".workbuddy/mcp.json",
        "scope": "project (UI-managed) or user (~/.workbuddy/mcp.json)",
        "generator": "MANUAL_TEMPLATE_ONLY",
        "official": "https://www.workbuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/Function-Description/MCP-Guide",
        "evidence_kind": "OFFICIAL_DOC_SNIPPET",
        "notes": ("The documented format is the standard mcpServers object, but the file is "
                  "created and saved through the in-app MCP editor (插件 → MCP 服务器 → 配置 "
                  "MCP) and the app must be restarted. Writing it behind the UI can be "
                  "overwritten or ignored, so the generator only emits a template. The template "
                  "sets AGENTHUB_MCP_PROFILE=readonly; disable the 8 execution tools in the UI "
                  "too when per-tool switches are available."),
    },
    "deepseek": {
        "label": "DeepSeek",
        "vendor": "DeepSeek",
        "kind": "model + API provider (chat product is not a documented MCP host)",
        "transport": "n/a for the chat product",
        "format": "none",
        "file": "",
        "scope": "n/a",
        "generator": "RECLASSIFIED_NOT_A_HOST",
        "official": "https://api-docs.deepseek.com/guides/anthropic_api",
        "evidence_kind": "OFFICIAL_DOC_SNIPPET",
        "notes": ("DeepSeek exposes an Anthropic-compatible endpoint. DeepSeek-as-model reaches "
                  "MCP only through a host such as Claude Code (ANTHROPIC_BASE_URL="
                  "https://api.deepseek.com/anthropic). No official chat-window MCP config is "
                  "documented, so no .mcp.json is generated under the DeepSeek name."),
    },
    "doubao": {
        "label": "Doubao",
        "vendor": "ByteDance",
        "kind": "chat product",
        "transport": "n/a",
        "format": "none",
        "file": "",
        "scope": "n/a",
        "generator": "UNSUPPORTED",
        "official": "",
        "evidence_kind": "PRODUCT_INTERNAL",
        "notes": "Internal/local client; not an external MCP host in this product.",
    },
}

JSON_FORMATS = {"claude_project_json", "settings_json", "mcp_config_json",
                "opencode_json", "workbuddy_mcp_json"}


def client_record(client_key: str) -> dict:
    record = dict(CLIENTS.get(client_key) or {})
    record["client"] = client_key
    record["config_path_hint"] = record.get("file") or ""
    record["project_scoped"] = str(record.get("scope", "")).startswith(("project", "workspace"))
    return record


def registry_document() -> dict:
    return {
        "schema": REGISTRY_SCHEMA,
        "server_name": SERVER_NAME,
        "clients": [client_record(key) for key in CLIENTS],
        "global_config_touched": False,
        "credentials_included": False,
        "note": "One registry drives generate/verify/diagnose/remove and the capability matrix.",
    }


def default_agenthub_root() -> Path:
    configured = os.environ.get("AGENTHUB_ROOT", "").strip()
    if configured:
        return Path(configured)
    # v0.3.0: this package lives at <app_root>/agenthub_n03, so the program root
    # is its parent.  No lab/experimental path fallback and no cwd guess: an
    # installed copy must never emit a path outside its own program root.
    return Path(__file__).resolve().parents[2]


def server_spec(agenthub_root: Path) -> dict:
    root = Path(agenthub_root).resolve()
    python = root / ".venv" / "Scripts" / "python.exe"
    if not python.is_file():
        python = root / ".venv" / "bin" / "python"
    command = str(python) if python.is_file() else "python"
    server = root / "src" / "personal" / "controller" / "mcp_server.py"
    profile = os.environ.get("AGENTHUB_MCP_PROFILE", "readonly").strip().lower()
    if profile not in {"readonly", "all"}:
        profile = "readonly"
    env = {"PYTHONPATH": str(root), "PYTHONUTF8": "1", "AGENTHUB_MCP_PROFILE": profile}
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
        "tool_profile": profile,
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


def _gemini_document(spec: dict) -> dict:
    entry: dict[str, Any] = {
        "command": spec["command"],
        "args": list(spec["args"]),
        "env": dict(spec["env"]),
        "timeout": 30000,
    }
    if spec.get("tool_profile") == "readonly":
        entry["includeTools"] = list(READ_ONLY_TOOLS)
    return {"mcpServers": {SERVER_NAME: entry}}


def _antigravity_document(spec: dict) -> dict:
    entry: dict[str, Any] = {
        "command": spec["command"],
        "args": list(spec["args"]),
        "env": dict(spec["env"]),
    }
    if spec.get("tool_profile") == "readonly":
        entry["disabledTools"] = list(WRITE_TOOLS)
    return {"mcpServers": {SERVER_NAME: entry}}


def _opencode_document(spec: dict, *, legacy: bool = False) -> dict:
    if legacy:
        # V1 shape: name directly under mcp, 'enabled' instead of 'disabled'.
        return {"$schema": "https://opencode.ai/config.json",
                "mcp": {SERVER_NAME: {
                    "type": "local",
                    "command": [spec["command"], *spec["args"]],
                    "environment": dict(spec["env"]),
                    "enabled": True,
                }}}
    # V2 shape (current docs).
    return {"$schema": "https://opencode.ai/config.json",
            "mcp": {"servers": {SERVER_NAME: {
                "type": "local",
                "command": [spec["command"], *spec["args"]],
                "environment": dict(spec["env"]),
                "protocol": "legacy",
                "codemode": False,
                "disabled": False,
            }}}}


def _workbuddy_document(spec: dict) -> dict:
    return {
        "mcpServers": {
            SERVER_NAME: {
                "type": "stdio",
                "command": spec["command"],
                "args": list(spec["args"]),
                "env": dict(spec["env"]),
                "description": "AgentHub Controller (read-only tools first)",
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


def suggested_data_root() -> str:
    """W06 suggestion for the refusal hint - never an author machine path."""
    root = default_agenthub_root()
    try:
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from agenthub_data_root import suggested_root
        return str(suggested_root())
    except Exception:  # noqa: BLE001 - a hint must never break the refusal path
        return "<DATA_ROOT>"


# --- JSONC helpers ------------------------------------------------------------
_STRING_OR_COMMENT = re.compile(r'("(?:\\.|[^"\\])*")|(?://[^\n]*)|(?:/\*.*?\*/)', re.S)


def _strip_jsonc(text: str) -> str:
    """Remove comments and trailing commas without touching string contents."""
    no_comments = _STRING_OR_COMMENT.sub(lambda m: m.group(1) or "", text)
    return re.sub(r",(\s*[}\]])", r"\1", no_comments)


def read_jsonc(path: Path) -> Any:
    text = Path(path).read_text(encoding="utf-8-sig")
    try:
        return json.loads(text)
    except ValueError:
        return json.loads(_strip_jsonc(text))


# --- shared extraction --------------------------------------------------------
def config_path_for(client_key: str, project_dir: Path) -> Path:
    record = CLIENTS[client_key]
    return (Path(project_dir) / record["file"]).resolve()


def extract_server(document: Any, client_key: str) -> dict | None:
    if not isinstance(document, dict):
        return None
    if CLIENTS[client_key]["format"] == "opencode_json":
        node = document.get("mcp")
        if isinstance(node, dict) and isinstance(node.get("servers"), dict):
            return node["servers"].get(SERVER_NAME)
        if isinstance(node, dict):
            return node.get(SERVER_NAME)  # legacy V1
        return None
    servers = document.get("mcpServers") or {}
    return servers.get(SERVER_NAME) if isinstance(servers, dict) else None


def normalize_spec(server_entry: dict, client_key: str) -> dict:
    """Client config -> the command/args/env triple the generator would emit."""
    command = server_entry.get("command")
    if isinstance(command, list):
        return {"command": command[0] if command else "",
                "args": list(command[1:]),
                "env": dict(server_entry.get("environment") or {})}
    if client_key == "opencode":
        return {"command": command or "",
                "args": list(server_entry.get("args") or []),
                "env": dict(server_entry.get("environment") or {})}
    return {"command": command or "",
            "args": list(server_entry.get("args") or []),
            "env": dict(server_entry.get("env") or {})}


# --- main entry points --------------------------------------------------------
def generate(client_key: str, project_dir: Path, *, agenthub_root: Path | None = None,
             merge: bool = False, dry_run: bool = False, allow_codex: bool = False,
             opencode_legacy: bool = False) -> dict:
    root = Path(agenthub_root) if agenthub_root else default_agenthub_root()
    record = CLIENTS.get(client_key)
    base = {
        "schema": SCHEMA,
        "client": client_key,
        "project_dir": str(Path(project_dir).resolve()),
        "agenthub_root": str(root),
        "server_name": SERVER_NAME,
        "global_config_touched": False,
        "credentials_included": False,
        "model_requests": 0,
        "tool_profile": (server_spec(root).get("tool_profile")
                         if record and record.get("generator") in {"WRITE_PROJECT_FILE",
                                                                  "MANUAL_TEMPLATE_ONLY"}
                         else None),
        "server_file_exists": (root / "src" / "personal" / "controller" / "mcp_server.py").is_file(),
    }
    if not record:
        return {**base, "status": "UNSUPPORTED", "reason": "UNKNOWN_CLIENT"}
    # V08: refuse to emit a config without an explicit data root. The old
    # behaviour silently produced a client bound to a historical launcher
    # default directory, i.e. somebody else's projects.
    if not os.environ.get("AGENTHUB_DATA_DIR", "").strip():
        return {**base, "status": "REFUSED", "reason": "DATA_ROOT_UNSET",
                "next_command": (
                    '$env:AGENTHUB_DATA_DIR="%s"; '
                    "python -m agenthub_n03 mcp generate --client %s --project-dir \"%s\""
                    % (suggested_data_root(), client_key, Path(project_dir).resolve()))}
    # W06 DATA_ROOT_CONTRACT (AGENTHUB_DATA_ROOT_V1): absolute, existing, and
    # outside the program tree. No implicit <app_root>/data fallback.
    data_root = Path(os.environ["AGENTHUB_DATA_DIR"]).expanduser()
    if not data_root.is_absolute():
        return {**base, "status": "REFUSED", "reason": "DATA_ROOT_RELATIVE",
                "data_root": str(data_root)}
    resolved_data = data_root.resolve()
    if not resolved_data.is_dir():
        return {**base, "status": "REFUSED", "reason": "DATA_ROOT_MISSING",
                "data_root": str(resolved_data)}
    try:
        resolved_data.relative_to(root.resolve())
        return {**base, "status": "REFUSED", "reason": "DATA_ROOT_INSIDE_APP",
                "data_root": str(resolved_data)}
    except ValueError:
        pass
    if record["generator"] == "UNSUPPORTED":
        return {**base, "status": "UNSUPPORTED",
                "reason": "LOCAL_IS_INTERNAL" if client_key == "local"
                else "NO_VERIFIED_PROJECT_MCP_FORMAT_FOR_THIS_CLIENT"}
    if record["generator"] == "RECLASSIFIED_NOT_A_HOST":
        return {**base, "status": "RECLASSIFIED_NOT_A_HOST",
                "reason": "DEEPSEEK_CHAT_HAS_NO_DOCUMENTED_MCP_HOST",
                "next_action": ("Use client 'claude-code' (or another MCP host) and point its model "
                                "endpoint at https://api.deepseek.com/anthropic; the MCP config itself "
                                "stays a normal host config."),
                "official": record["official"]}
    if record["generator"] == "MANUAL_TEMPLATE_ONLY":
        return {**base, "status": "MANUAL_TEMPLATE_ONLY",
                "reason": "UI_OWNS_THE_CONFIG_FILE",
                "template": _workbuddy_document(server_spec(root)),
                "next_action": ("WorkBuddy 插件 → MCP 服务器 → 配置 MCP: paste the template, save, "
                                "restart the app, then check the green status dot."),
                "official": record["official"]}
    if record["generator"] == "DISABLED_BY_POLICY" and not allow_codex:
        return {**base, "status": "DISABLED_BY_POLICY",
                "reason": "CODEX_DISABLED_IN_THIS_TASK",
                "next_action": "Codex stays disabled for AE05; pass --allow-codex only outside this task."}

    spec = server_spec(root)
    project = Path(project_dir).resolve()
    base["server_file_exists"] = spec["server_file_exists"]
    if not spec["server_file_exists"]:
        return {**base, "status": "REFUSED",
                "reason": "CONTROLLER_MCP_SERVER_NOT_FOUND",
                "detail": spec["server_file"]}

    if client_key == "claude-code":
        filename, document, format_name = ".mcp.json", _claude_document(spec), "claude_project_json"
    elif client_key == "gemini":
        filename, document, format_name = ".gemini/settings.json", _gemini_document(spec), "settings_json"
    elif client_key == "antigravity":
        filename, document, format_name = ".agents/mcp_config.json", _antigravity_document(spec), "mcp_config_json"
    elif client_key == "opencode":
        filename, document, format_name = "opencode.json", _opencode_document(spec, legacy=opencode_legacy), "opencode_json"
    elif client_key == "workbuddy":
        filename, document, format_name = ".workbuddy/mcp.json", _workbuddy_document(spec), "workbuddy_mcp_json"
    elif client_key == "codex":
        filename = "agenthub.codex.mcp.toml"
        return _write_text_target(base, project / filename, _codex_toml(spec), merge=merge,
                                  dry_run=dry_run, format_name="codex_toml_fragment",
                                  apply_hint="Codex reads CODEX_HOME config or a trusted "
                                             ".codex/config.toml; merge this fragment manually. "
                                             "The wizard never edits it.")
    else:
        return {**base, "status": "UNSUPPORTED", "reason": "UNKNOWN_CLIENT"}

    target = project / filename
    refusal = _refuse_global(project, filename)
    if refusal:
        return {**base, "status": "REFUSED", "reason": refusal}
    if not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if not merge:
            return {**base, "status": "REFUSED",
                    "reason": "PROJECT_CONFIG_EXISTS_USE_MERGE",
                    "path": str(target),
                    "next_command": (
                        "python -m agenthub_n03 mcp generate --client %s "
                        "--project-dir \"%s\" --merge" % (client_key, project))}
        try:
            existing = read_jsonc(target)
        except (OSError, ValueError):
            return {**base, "status": "REFUSED",
                    "reason": "EXISTING_CONFIG_UNREADABLE", "path": str(target)}
        if not isinstance(existing, dict):
            return {**base, "status": "REFUSED",
                    "reason": "EXISTING_CONFIG_NOT_OBJECT", "path": str(target)}
        entry = document["mcp"]["servers"][SERVER_NAME] if format_name == "opencode_json" else document["mcpServers"][SERVER_NAME]
        if format_name == "opencode_json":
            mcp_section = existing.setdefault("mcp", {})
            if not isinstance(mcp_section, dict):
                return {**base, "status": "REFUSED", "reason": "EXISTING_SECTION_NOT_OBJECT",
                        "path": str(target)}
            servers = mcp_section if opencode_legacy else mcp_section.setdefault("servers", {})
        else:
            servers = existing.setdefault("mcpServers", {})
        if not isinstance(servers, dict):
            return {**base, "status": "REFUSED", "reason": "EXISTING_SECTION_NOT_OBJECT",
                    "path": str(target)}
        if SERVER_NAME in servers and servers[SERVER_NAME] != entry:
            return {**base, "status": "REFUSED",
                    "reason": "MCP_SERVER_CONFLICT", "path": str(target),
                    "detail": {"existing": servers[SERVER_NAME], "generated": entry},
                    "next_action": (
                        "the project already declares a different agenthub-controller; "
                        "delete that entry (or point AGENTHUB_ROOT at that install) and rerun with --merge")}
        servers[SERVER_NAME] = entry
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


def remove(client_key: str, project_dir: Path, *, dry_run: bool = False,
           keep_backup: bool = True) -> dict:
    """Remove only the AgentHub entry from a project-scoped config.

    The file itself is never deleted; a timestamped backup keeps the operation
    reversible, and other keys in the same file stay untouched.
    """
    record = CLIENTS.get(client_key)
    base = {"schema": "agenthub.n03.mcp-removal/1", "client": client_key,
            "project_dir": str(Path(project_dir).resolve())}
    if not record:
        return {**base, "status": "UNSUPPORTED", "reason": "UNKNOWN_CLIENT"}
    if record["format"] not in JSON_FORMATS:
        return {**base, "status": "REFUSED", "reason": "NON_JSON_FORMAT_MANUAL_REMOVE",
                "detail": "TOML fragments are merged by hand; remove the [mcp_servers.%s] table manually." % SERVER_NAME}
    path = config_path_for(client_key, project_dir)
    if not path.is_file():
        return {**base, "status": "NOT_FOUND", "path": str(path)}
    try:
        document = read_jsonc(path)
    except (OSError, ValueError) as exc:
        return {**base, "status": "REFUSED", "reason": "CONFIG_UNREADABLE",
                "path": str(path), "detail": str(exc)}
    removed = False
    if record["format"] == "opencode_json":
        node = document.get("mcp") if isinstance(document, dict) else None
        if isinstance(node, dict) and isinstance(node.get("servers"), dict) and SERVER_NAME in node["servers"]:
            node["servers"].pop(SERVER_NAME)
            removed = True
        elif isinstance(node, dict) and SERVER_NAME in node:
            node.pop(SERVER_NAME)
            removed = True
    else:
        servers = document.get("mcpServers") if isinstance(document, dict) else None
        if isinstance(servers, dict) and SERVER_NAME in servers:
            servers.pop(SERVER_NAME)
            removed = True
    if not removed:
        return {**base, "status": "NOT_PRESENT", "path": str(path)}
    if dry_run:
        return {**base, "status": "DRY_RUN", "path": str(path),
                "remaining": json.dumps(document, ensure_ascii=False)[:400]}
    backup = None
    if keep_backup:
        stamp = time.strftime("%Y%m%dT%H%M%S")
        backup = path.with_name(path.name + ".ae05-backup-" + stamp)
        backup.write_bytes(path.read_bytes())
    write_json_atomic(path, document)
    return {**base, "status": "REMOVED", "path": str(path),
            "backup": str(backup) if backup else None,
            "remaining": json.dumps(document, ensure_ascii=False)[:400]}


def diagnose(client_key: str, project_dir: Path, *, agenthub_root: Path | None = None) -> dict:
    """Static checks only: no server process is started here."""
    root = Path(agenthub_root) if agenthub_root else default_agenthub_root()
    record = CLIENTS.get(client_key) or {}
    path = config_path_for(client_key, project_dir) if record.get("file") else None
    findings: list[dict] = []
    level = "OK"

    def note(code, severity, message):
        nonlocal level
        findings.append({"code": code, "severity": severity, "message": message})
        if severity == "ERROR":
            level = "BROKEN"
        elif severity == "WARN" and level == "OK":
            level = "WARN"

    server_file = root / "src" / "personal" / "controller" / "mcp_server.py"
    python = root / ".venv" / "Scripts" / "python.exe"
    if not server_file.is_file():
        note("MCP_SERVER_MISSING", "ERROR", "missing %s" % server_file)
    if not python.is_file():
        note("VENV_PYTHON_MISSING", "WARN",
             "missing %s (generated config falls back to bare python)" % python)
    data_env = os.environ.get("AGENTHUB_DATA_DIR", "").strip()
    if not data_env:
        note("DATA_ROOT_ENV_UNSET", "ERROR", "AGENTHUB_DATA_DIR is not set for this process")
    elif not Path(data_env).is_dir():
        note("DATA_ROOT_MISSING", "ERROR", "AGENTHUB_DATA_DIR does not exist: %s" % data_env)
    else:
        note("DATA_ROOT_OK", "INFO", "data root: %s" % data_env)

    entry = None
    if not path:
        note("NO_CONFIG_FOR_CLIENT", "ERROR", "client %r has no project config file" % client_key)
    elif not path.is_file():
        note("CONFIG_MISSING", "ERROR", "run generate first: %s" % path)
    else:
        document = None
        try:
            document = read_jsonc(path)
        except (OSError, ValueError) as exc:
            note("CONFIG_UNPARSEABLE", "ERROR", "%s" % exc)
        if document is not None:
            entry = extract_server(document, client_key)
            if not entry:
                note("SERVER_ENTRY_MISSING", "ERROR",
                     "no %s entry in %s" % (SERVER_NAME, path))
            elif record.get("format") == "opencode_json":
                node = document.get("mcp") or {}
                if isinstance(node, dict) and SERVER_NAME in node and "servers" not in node:
                    note("OPENCODE_V1_SHAPE", "WARN",
                         "V1 shape (name directly under mcp); OpenCode V2 ignores it - regenerate")
            if entry:
                spec = normalize_spec(entry, client_key)
                command = spec["command"]
                if not command:
                    note("COMMAND_MISSING", "ERROR", "server entry has no command")
                elif not Path(command).is_file() and command != "python":
                    note("COMMAND_NOT_FOUND", "WARN",
                         "command does not resolve to a file: %s" % command)
                if not spec["env"].get("AGENTHUB_DATA_DIR"):
                    note("CONFIG_DATA_ROOT_MISSING", "WARN",
                         "server env has no AGENTHUB_DATA_DIR; the client would inherit its own")
                profile = spec["env"].get("AGENTHUB_MCP_PROFILE", "")
                if profile != "readonly":
                    note("TOOL_PROFILE_NOT_READONLY", "WARN",
                         "server env profile is %r; execution tools stay exposed" % (profile or "all"))
    return {"schema": "agenthub.n03.mcp-diagnosis/1", "client": client_key,
            "client_label": record.get("label"), "config": str(path) if path else None,
            "agenthub_root": str(root), "verdict": level, "findings": findings,
            "server_entry": entry, "model_requests": 0}


def template_document(client_key: str, *, app_root: str = "<APP_ROOT>",
                      data_root: str = "<DATA_ROOT>") -> Any:
    """Deterministic template with placeholders (no machine paths, no secrets)."""
    fake = {"command": app_root + r"\.venv\Scripts\python.exe",
            "args": ["-u", app_root + r"\src\personal\controller\mcp_server.py"],
            "env": {"AGENTHUB_DATA_DIR": data_root, "PYTHONPATH": app_root, "PYTHONUTF8": "1",
                    "AGENTHUB_MCP_PROFILE": "readonly"},
            "server_file": app_root + r"\src\personal\controller\mcp_server.py",
            "server_file_exists": True,
            "python_exists": True,
            "tool_profile": "readonly"}
    builders = {
        "claude-code": _claude_document,
        "gemini": _gemini_document,
        "antigravity": _antigravity_document,
        "opencode": _opencode_document,
        "workbuddy": _workbuddy_document,
        "codex": _codex_toml,
    }
    return builders[client_key](fake)
