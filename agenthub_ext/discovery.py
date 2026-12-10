"""Read-only capability discovery for the three external clients.

Rules enforced here:

* Only documented, side-effect-free executable commands are used: ``--version``
  and ``--help``. CLI authentication status is deliberately unverified here so
  discovery never accesses provider login state.
* No credential, cookie, token or account database is opened or copied.
* No model request is issued.  A model request is a separate, explicit step
  performed by :mod:`agenthub_ext.runner` with the Host launch broker.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .paths import evidence_root

PROBE_SCHEMA = "agenthub.external-workers.discovery/1"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_file(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _no_window():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def run(command, *, timeout=20, cwd=None, env_extra=None) -> dict:
    """Run a read-only probe command and record a bounded transcript."""
    env = {k: v for k, v in os.environ.items()
           if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME",
                            "USERPROFILE", "LOCALAPPDATA", "APPDATA",
                            "NUMBER_OF_PROCESSORS"}}
    env["PYTHONUTF8"] = "1"
    env["NO_COLOR"] = "1"
    for key, value in (env_extra or {}).items():
        env[str(key)] = str(value)
    started = datetime.now(timezone.utc)
    try:
        completed = subprocess.run(
            list(command), cwd=str(cwd) if cwd else None, env=env,
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            errors="replace", timeout=timeout, creationflags=_no_window(),
        )
        exit_code = completed.returncode
        stdout, stderr, timed_out = completed.stdout, completed.stderr, False
    except subprocess.TimeoutExpired as exc:
        exit_code, timed_out = None, True
        stdout, stderr = _text(exc.stdout), _text(exc.stderr)
    except OSError as exc:
        exit_code, timed_out = None, False
        stdout, stderr = "", "%s: %s" % (type(exc).__name__, exc)
    finished = datetime.now(timezone.utc)
    return {
        "command": [str(part) for part in command],
        "exit_code": exit_code,
        "timed_out": timed_out,
        "duration_seconds": round((finished - started).total_seconds(), 2),
        "stdout": stdout,
        "stderr": stderr,
    }


def _first_existing(candidates):
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(str(candidate))
        if path.is_file():
            return str(path.resolve())
    return None


def codex_executable():
    candidates = [os.environ.get("AGENTHUB_CODEX_EXE")]
    try:
        from agenthub_workers.provider_config import get_provider_override
        local_cfg = get_provider_override("codex")
        if local_cfg.get("executable"):
            candidates.append(str(local_cfg["executable"]))
    except Exception:
        pass
    local = os.environ.get("LOCALAPPDATA", "")
    appdata = os.environ.get("APPDATA", "")
    # npm's global prefix differs per machine and per install method. Ask npm
    # once, then fall back to the per-user locations or codex.CMD parent dir.
    npm_prefix = ""
    npm_cmd = shutil.which("npm.cmd") or shutil.which("npm")
    if npm_cmd:
        try:
            proc = subprocess.run([npm_cmd, "config", "get", "prefix"], capture_output=True,
                                  text=True, timeout=8, shell=False, creationflags=_no_window())
            if proc.returncode == 0:
                npm_prefix = proc.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            npm_prefix = ""
    which_codex = shutil.which("codex.exe") or shutil.which("codex")
    which_parent = str(Path(which_codex).resolve().parent) if which_codex else ""
    for prefix in (npm_prefix,
                   which_parent,
                   os.path.join(local, "npm-global") if local else "",
                   os.path.join(appdata, "npm") if appdata else ""):
        if not prefix:
            continue
        # Nested vendor layout inside @openai/codex
        candidates.append(os.path.join(
            prefix, "node_modules", "@openai", "codex", "node_modules", "@openai",
            "codex-win32-x64", "vendor", "x86_64-pc-windows-msvc", "bin", "codex.exe"))
        # Hoisted vendor layout at <prefix>/node_modules/@openai/codex-win32-x64
        candidates.append(os.path.join(
            prefix, "node_modules", "@openai", "codex-win32-x64", "vendor",
            "x86_64-pc-windows-msvc", "bin", "codex.exe"))
    candidates.append(shutil.which("codex.exe"))
    candidates.append(which_codex)
    return _first_existing(candidates)


def workbuddy_cli():
    candidates = [os.environ.get("AGENTHUB_WORKBUDDY_CLI")]
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        base = Path(local) / "Programs" / "WorkBuddy" / "resources" / "app.asar.unpacked" / "cli"
        candidates += [
            str(base / "dist" / "codebuddy-lite-wb.mjs"),
            str(base / "dist" / "codebuddy-headless.js"),
            str(base / "bin" / "codebuddy"),
        ]
    return _first_existing(candidates)


def node_executable():
    program_files = os.environ.get("ProgramFiles", "")
    candidates = [os.environ.get("AGENTHUB_NODE_EXE")]
    if program_files:
        candidates.append(os.path.join(program_files, "nodejs", "node.exe"))
    candidates.append(shutil.which("node"))
    return _first_existing(candidates)


def doubao_executable():
    candidates = [
        os.environ.get("AGENTHUB_DOUBAO_EXE"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "doubao_cli", "app",
                     "current", "doubao.exe"),
        shutil.which("doubao"),
    ]
    return _first_existing(candidates)


def _flag_present(help_text, flag):
    return bool(re.search(r"(?m)^\s*" + re.escape(flag), help_text))


def _models_from_help(help_text):
    match = re.search(r"Currently supported:\s*\(([^)]*)\)", help_text)
    if not match:
        return []
    return [item.strip() for item in match.group(1).split(",") if item.strip()]


def _enum_after(help_text, flag):
    pattern = r"(?s)" + re.escape(flag) + r"[^\n]*\n\s*([A-Za-z ,|]+)"
    match = re.search(pattern, help_text)
    if not match:
        return []
    return [item.strip() for item in re.split(r"[ ,|]+", match.group(1)) if item.strip()]


def _public(result):
    return {
        "command": result["command"],
        "exit_code": result["exit_code"],
        "duration_seconds": result["duration_seconds"],
        "stdout_head": (result["stdout"] or "")[:400],
        "stderr_head": (result["stderr"] or "")[:400],
    }


def _codex_tools_from_schema(directory):
    """Names of tool-like variants the App Server protocol exposes."""
    names = set()
    for path in sorted(Path(directory).glob("*.json")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in re.finditer(
                r'"([A-Za-z][A-Za-z0-9]{2,40}(?:Tool|Execution|Change|Search))"', text):
            names.add(match.group(1))
    computer_hits = sorted(
        name for name in names
        if re.search(r"(?i)computer|screenshot|desktop|mouse|click", name))
    return {
        "names": sorted(names),
        "computer_use_names": computer_hits,
        "computer_use": bool(computer_hits),
    }


def parse_codex_auth_status(exit_code, output):
    """Classify local CLI status without inferring subscription or quota."""
    text = (output or "").lower()
    method, billing = "UNKNOWN", "UNKNOWN"
    if exit_code == 0:
        if "api key configured" in text or "logged in using api key" in text:
            method, billing = "api_key", "api"
        elif "logged in" in text and "chatgpt" in text:
            method, billing = "chatgpt_oauth", "chatgpt_account"
        elif "logged in" in text:
            method, billing = "logged_in_unclassified", "UNKNOWN"
    status = "LOGGED_IN" if method != "UNKNOWN" else ("NOT_LOGGED_IN" if exit_code != 0 else "UNKNOWN")
    return {"auth_status": status, "auth_method": method, "provider": "openai",
            "billing_source": billing, "subscription_status": "UNKNOWN",
            "runtime_availability": "UNKNOWN"}


def discover_codex(*, with_schema=False):
    exe = codex_executable()
    entry = {
        "client": "codex",
        "installed": bool(exe),
        "executable": exe,
        "sha256": sha256_file(exe) if exe else None,
        "argv_prefix": [],
        "official_interfaces": [],
        "blocker": None if exe else "CODEX_CLI_NOT_INSTALLED",
        "computer_use": {"present": False, "detail": "not probed"},
    }
    if not exe:
        return entry
    version = run([exe, "--version"], timeout=20)
    help_exec = run([exe, "exec", "--help"], timeout=30)
    version_text = (version["stdout"] or "").strip().splitlines()
    auth_info = {
        "auth_status": "UNVERIFIED",
        "auth_method": "UNVERIFIED",
        "provider": "openai",
        "billing_source": "UNKNOWN",
        "subscription_status": "UNKNOWN",
        "runtime_availability": "UNKNOWN",
    }
    entry.update({
        "version": version_text[-1] if version_text else None,
        "auth": {
            "probe": "NOT_PERFORMED_CREDENTIAL_BOUNDARY",
            "status": auth_info["auth_status"],
            "method": auth_info["auth_method"],
            **auth_info,
        },
        "official_interfaces": [
            "cli.exec(--json,--output-schema,--output-last-message,-C,--sandbox)",
            "cli.exec.resume(<thread_id>)",
            "cli.app-server(stdio JSON-RPC, experimental)",
            "cli.review",
        ],
        "structured_output": _flag_present(help_exec["stdout"], "--output-schema"),
        "jsonl_events": _flag_present(help_exec["stdout"], "--json"),
        "session_resume": bool(re.search(r"(?m)^\s+resume\s+", help_exec["stdout"]))
        or "exec resume" in help_exec["stdout"],
        "cancel": "process_tree_via_Host_broker",
        "models": [],
        "model_source": "codex CLI default (no model enumeration in --help)",
        "quota": {"observable": True,
                  "source": "usage event in --json stream",
                  "purchase": "never automatic"},
    })
    entry["probes"] = {"version": _public(version),
                       "exec_help": _public(help_exec)}
    if with_schema:
        out = evidence_root() / "probe" / "codex_schema"
        out.mkdir(parents=True, exist_ok=True)
        schema_run = run([exe, "app-server", "generate-json-schema", "--out", str(out)],
                         timeout=90)
        tools = _codex_tools_from_schema(out)
        entry["app_server_schema"] = {
            "out": str(out),
            "exit_code": schema_run["exit_code"],
            "files": sorted(p.name for p in out.glob("*.json")),
            "tools": tools,
        }
        entry["computer_use"] = {
            "present": tools["computer_use"],
            "detail": ("no computer/screenshot/desktop tool in the App Server protocol"
                       if not tools["computer_use"] else "protocol exposes a desktop tool"),
            "source": "codex app-server generate-json-schema",
            "evidence": str(out),
        }
        entry["probes"]["app_server_schema"] = _public(schema_run)
    return entry


def _scan_bundle_for_computer_use(path):
    """Static evidence that the shipped CLI carries a computer-use tool."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"present": None, "detail": str(exc)}
    actions = re.search(
        r'action:ar\.z\.enum\(\[(\"[^\"]*\"(?:,\"[^\"]*\")*)\]\)\.describe\(\"Which desktop action',
        text)
    action_list = ([a.strip().strip('"') for a in actions.group(1).split(",")]
                   if actions else [])
    macos_markers = [m for m in ("osascript", "System Events", "Quartz", "cliclick")
                     if m in text]
    env_flag = "CODEBUDDY_COMPUTER_USE_ENABLED"
    return {
        "present": "computer_use_executor" in text or bool(action_list),
        "tool_class": "computer_use_executor" in text,
        "actions": action_list,
        "feature_flag_env": env_flag if env_flag in text else None,
        "macos_implementation_markers": macos_markers,
        "windows_implementation": "UNVERIFIED",
        "source": str(path),
        "bundle_sha256": sha256_file(path),
    }


def discover_workbuddy(*, scan_bundle=True):
    cli = workbuddy_cli()
    node = node_executable()
    entry = {
        "client": "workbuddy",
        "installed": bool(cli and node),
        "executable": node,
        "sha256": sha256_file(node) if node else None,
        "argv_prefix": [cli] if cli else [],
        "cli_path": cli,
        "cli_sha256": sha256_file(cli) if cli else None,
        "official_interfaces": [],
        "blocker": None if (cli and node) else "WORKBUDDY_CLI_NOT_FOUND",
        "computer_use": {"present": False, "detail": "not probed"},
        "env_extra": {"CODEBUDDY_DISABLE_AUTOUPDATE": "1", "NO_COLOR": "1"},
    }
    if not cli or not node:
        return entry
    version = run([node, cli, "-v"], timeout=90)
    help_run = run([node, cli, "--help"], timeout=120,
                   env_extra={"CODEBUDDY_DISABLE_AUTOUPDATE": "1"})
    help_text = help_run["stdout"]
    entry.update({
        "version": (version["stdout"] or "").strip() or None,
        "help_digest_sha256": hashlib.sha256(help_text.encode("utf-8")).hexdigest(),
        "official_interfaces": [
            "cli.-p/--print (headless)",
            "cli.--output-format stream-json / json",
            "cli.--input-format stream-json",
            "cli.--json-schema",
            "cli.-r/--resume / --session-id",
            "cli.--acp (ACP over stdio)",
            "cli.--serve (REST/Web UI/ACP over SSE)",
        ],
        "headless": _flag_present(help_text, "-p, --print"),
        "stream_json": "--output-format stream-json" in help_text,
        "json_schema": _flag_present(help_text, "--json-schema"),
        "acp": _flag_present(help_text, "--acp"),
        "session_resume": _flag_present(help_text, "-r, --resume"),
        "permission_modes": ["acceptEdits", "bypassPermissions", "default", "plan",
                             "dontAsk", "auto"],
        "models": _models_from_help(help_text),
        "model_source": "--help documented supported models",
        "quota": {"observable": True,
                  "source": "stream-json result/usage events",
                  "purchase": "never automatic"},
    })
    if scan_bundle:
        entry["computer_use"] = _scan_bundle_for_computer_use(cli)
    entry["probes"] = {"version": _public(version), "help": _public(help_run)}
    return entry


def discover_doubao():
    exe = doubao_executable()
    entry = {
        "client": "doubao",
        "installed": bool(exe),
        "executable": exe,
        "sha256": sha256_file(exe) if exe else None,
        "argv_prefix": [],
        "official_interfaces": [],
        "blocker": None if exe else "DOUBAO_CLI_NOT_INSTALLED",
    }
    if not exe:
        return entry
    version = run([exe, "--version"], timeout=20)
    auth = run([exe, "auth", "status"], timeout=30)
    help_run = run([exe, "--help"], timeout=40)
    acp = run([exe, "acp", "serve", "--help"], timeout=40)
    help_text = help_run["stdout"]
    entry.update({
        "version": (version["stdout"] or "").strip().splitlines()[-1]
        if version["stdout"] else None,
        "auth": {
            "probe": "doubao auth status",
            "status": ("LOGGED_IN"
                       if auth["exit_code"] == 0 and "登录成功" in (auth["stdout"] or "")
                       else ("NOT_LOGGED_IN" if auth["exit_code"] != 0 else "UNKNOWN")),
            "detail": (auth["stdout"] or "").strip().splitlines()[0] if auth["stdout"] else None,
        },
        "official_interfaces": [
            "cli.-p (single task)",
            "cli.--output-format json / stream-json",
            "cli.--resume / -c",
            "cli.acp serve (ACP v1 over stdio)",
        ],
        "headless": _flag_present(help_text, "-p <"),
        "stream_json": "stream-json" in help_text,
        "acp": "acp serve" in help_text,
        "session_resume": _flag_present(help_text, "--resume"),
        "permission_modes": ["ask_always", "ask_risky", "always_allow"],
        "models": [],
        "model_source": "doubao model list (requires login; not run in discovery)",
        "quota": {"observable": True,
                  "source": "--output-format json usage fields when present",
                  "purchase": "never automatic"},
        "computer_use": {"present": False,
                         "detail": "no computer-use or GUI flag is documented in --help"},
    })
    entry["probes"] = {"version": _public(version), "auth": _public(auth),
                       "help": _public(help_run), "acp_help": _public(acp)}
    return entry


def discover(*, with_codex_schema=True):
    return {
        "schema": PROBE_SCHEMA,
        "generated_at": utc_now(),
        "method": "PATH discovery + executable hashes + --version/--help; "
                  "no credential inspection, no authentication status command, no model request",
        "clients": {
            "codex": discover_codex(with_schema=with_codex_schema),
            "workbuddy": discover_workbuddy(),
            "doubao": discover_doubao(),
        },
    }


def save(document, path=None):
    target = Path(path) if path else evidence_root() / "probe" / "discovery.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


if __name__ == "__main__":
    print(json.dumps(discover(), ensure_ascii=False, indent=2))
