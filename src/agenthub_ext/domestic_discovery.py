# -*- coding: utf-8 -*-
"""Read-only discovery/doctor for R17-E06 domestic model resources.

Boundary rules enforced here:

* only ``--version`` / ``--help`` / ``model list`` / ``auth status`` style
  probes are executed - never ``-p``, ``--print`` or a model request;
* local HTTP probes are ``GET /v1/models`` only, with no Authorization header
  and no request body;
* account identifiers from ``doubao auth status`` are never returned;
* no credential file, cookie store or token cache is opened;
* no client installation is modified.

The output is a discovery report, not an acceptance record.  A resource that has
not produced a real, evidenced request stays UNVERIFIED.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import domestic_resources as descriptors
from .discovery import run, sha256_file

SCHEMA = "agenthub.r17.e06.domestic-doctor/1"
LATEST_DOC_VERSION = "2.191.1"
DEFAULT_TIMEOUT = 2.0

DEFAULT_LOCAL_ENDPOINTS = [
    {
        "endpoint": "http://127.0.0.1:8788/v1/models",
        "label": "wb-proxy",
        "eligibility": "DO_NOT_INTEGRATE",
        "reason": "Unofficial local gateway; README documents desktop-token extraction and identity-header rewriting.",
    },
    {
        "endpoint": "http://127.0.0.1:8789/v1/models",
        "label": "doubao-web relay",
        "eligibility": "DO_NOT_INTEGRATE",
        "reason": "Browser/desktop-session relay; not a supported model API.",
    },
    {
        "endpoint": "http://127.0.0.1:8790/v1/models",
        "label": "wb-shim",
        "eligibility": "DO_NOT_INTEGRATE",
        "reason": "Unofficial WorkBuddy shim sharing account tokens and credits.",
    },
    {
        "endpoint": "http://127.0.0.1:8791/v1/models",
        "label": "modelscope shim",
        "eligibility": "DO_NOT_INTEGRATE",
        "reason": "Third-party free-quota proxy outside AgentHub control.",
    },
    {
        "endpoint": "http://127.0.0.1:8792/v1/models",
        "label": "doubao-web relay v6",
        "eligibility": "DO_NOT_INTEGRATE",
        "reason": "CDP/browser-session relay; consumer web automation is not an approved channel.",
    },
    {
        "endpoint": "http://127.0.0.1:3000/v1/models",
        "label": "aiproxy management gateway",
        "eligibility": "DO_NOT_INTEGRATE",
        "reason": "Bearer-token management gateway, not a model catalog.",
    },
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _flag_present(help_text: str, flag: str) -> bool:
    return bool(re.search(r"(?m)^\s*" + re.escape(flag), help_text or ""))


def _public(result: dict) -> dict:
    return {
        "command": result.get("command"),
        "exit_code": result.get("exit_code"),
        "duration_seconds": result.get("duration_seconds"),
        "stdout_head": (result.get("stdout") or "")[:400],
        "stderr_head": (result.get("stderr") or "")[:400],
    }


# ---------------------------------------------------------------------------
# local HTTP model catalogs (read-only, no auth)
# ---------------------------------------------------------------------------

def probe_http_models(url: str, *, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """GET a model catalog without credentials or a generation body."""
    request = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Accept": "application/json",
            "User-Agent": "agenthub-r17-e06-discovery/1",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
            raw = response.read(1_000_000)
        try:
            payload = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            return {"endpoint": url, "reachable": True, "status": status,
                    "auth_required": False, "model_count": 0, "model_ids": [],
                    "error": "INVALID_JSON"}
        items = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            items = []
        ids = [str(item.get("id")) for item in items
               if isinstance(item, dict) and item.get("id") is not None]
        return {"endpoint": url, "reachable": True, "status": status,
                "auth_required": False, "model_count": len(ids), "model_ids": ids,
                "error": None}
    except urllib.error.HTTPError as exc:
        return {"endpoint": url, "reachable": True, "status": int(exc.code),
                "auth_required": int(exc.code) in (401, 403), "model_count": 0,
                "model_ids": [], "error": "HTTP_%d" % int(exc.code)}
    except Exception as exc:  # URLError, timeout, connection reset, ...
        return {"endpoint": url, "reachable": False, "status": None,
                "auth_required": False, "model_count": 0, "model_ids": [],
                "error": type(exc).__name__}


def probe_local_http(endpoints=None, *, timeout: float = DEFAULT_TIMEOUT) -> list:
    out = []
    for item in endpoints or DEFAULT_LOCAL_ENDPOINTS:
        result = probe_http_models(item["endpoint"], timeout=timeout)
        result.update({key: item[key] for key in ("label", "eligibility", "reason") if key in item})
        out.append(result)
    return out


# ---------------------------------------------------------------------------
# WorkBuddy CN / CodeBuddy Code
# ---------------------------------------------------------------------------

def find_workbuddy_cli(root=None) -> str | None:
    """Find the bundled WorkBuddy CLI, preferring versioned layouts.

    The legacy ``resources/app.asar.unpacked`` path is kept as a fallback, but
    current installs place the bundle under ``versions/<version>/resources``.
    """
    candidates = []
    env_path = os.environ.get("AGENTHUB_WORKBUDDY_CLI")
    if env_path:
        candidates.append(env_path)
    base = Path(root) if root else Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "WorkBuddy"
    if base.is_dir():
        versioned = sorted(
            base.glob("versions/*/resources/app.asar.unpacked/cli/dist/codebuddy-lite-wb.mjs"),
            reverse=True,
        )
        candidates.extend(str(path) for path in versioned)
        candidates.append(str(base / "resources" / "app.asar.unpacked" / "cli" / "dist" / "codebuddy-lite-wb.mjs"))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def find_codebuddy_cli() -> str | None:
    """Find the official npm CodeBuddy Code entry point (not a .cmd shim)."""
    candidates = [os.environ.get("AGENTHUB_CODEBUDDY_CLI")]
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        candidates.append(str(Path(appdata) / "npm" / "node_modules" / "@tencent-ai"
                              / "codebuddy-code" / "bin" / "codebuddy"))
    found = shutil.which("codebuddy")
    if found:
        candidates.append(found)
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and not str(candidate).lower().endswith((".cmd", ".bat", ".ps1")):
            return candidate
    return None


def _node_executable() -> str | None:
    candidates = [os.environ.get("AGENTHUB_NODE_EXE")]
    program_files = os.environ.get("ProgramFiles", "")
    if program_files:
        candidates.append(str(Path(program_files) / "nodejs" / "node.exe"))
    candidates.append(shutil.which("node"))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def parse_workbuddy_help(help_text: str) -> dict:
    match = re.search(r"Currently supported:\s*\(([^)]*)\)", help_text or "")
    models = [item.strip() for item in match.group(1).split(",") if item.strip()] if match else []
    permission_match = re.search(r"--permission-mode <mode>.*?Choices:\s*([a-zA-Z, ]+)", help_text or "")
    permissions = [item.strip() for item in permission_match.group(1).split(",") if item.strip()] \
        if permission_match else []
    auth_match = re.search(r"--auth <mode>.*?choices:\s*[\"']?([a-zA-Z, ]+)", help_text or "")
    auth_modes = [item.strip().strip("\"'") for item in auth_match.group(1).split(",") if item.strip()] \
        if auth_match else []
    return {
        "models": models,
        "headless": _flag_present(help_text, "-p, --print"),
        "stream_json": "--output-format stream-json" in (help_text or ""),
        "json_schema": _flag_present(help_text, "--json-schema"),
        "acp": _flag_present(help_text, "--acp"),
        "acp_transport": "--acp-transport" in (help_text or ""),
        "serve": _flag_present(help_text, "--serve"),
        "mcp": _flag_present(help_text, "--mcp-config"),
        "session_resume": _flag_present(help_text, "-r, --resume"),
        "bypass_flag": _flag_present(help_text, "-y, --dangerously-skip-permissions"),
        "permission_modes": permissions,
        "serve_auth_modes": auth_modes,
        "headless_tool_preauthorization": "pre-authorized" in (help_text or "").lower(),
    }


def _version_line(result: dict) -> str | None:
    text = (result.get("stdout") or "").strip()
    if not text:
        return None
    line = text.splitlines()[-1].strip()
    if line.lower().startswith("doubao "):
        line = line.split()[-1]
    return line


def probe_workbuddy(*, cli=None, node=None, timeout=120) -> dict:
    cli = cli or find_workbuddy_cli()
    node = node or _node_executable()
    if not cli or not node:
        return {"installed": False, "blocker": "WORKBUDDY_CLI_OR_NODE_NOT_FOUND",
                "auth": {"state": "UNKNOWN", "login_status_confirmable": False}}
    version = run([node, cli, "-v"], timeout=90,
                  env_extra={"CODEBUDDY_DISABLE_AUTOUPDATE": "1"})
    help_run = run([node, cli, "--help"], timeout=timeout,
                   env_extra={"CODEBUDDY_DISABLE_AUTOUPDATE": "1"})
    parsed = parse_workbuddy_help(help_run.get("stdout") or "")
    return {
        "installed": True,
        "cli_path": cli,
        "sha256": sha256_file(cli),
        "version": _version_line(version),
        "models": parsed["models"],
        "model_source": "cli_help",
        "auth": {"state": "UNKNOWN", "method": "BROWSER_LOGIN_OR_API_KEY",
                 "login_status_confirmable": False,
                 "probe": "NO_NONINVASIVE_AUTH_STATUS_COMMAND"},
        "capabilities": {
            "headless": parsed["headless"],
            "stream_json": parsed["stream_json"],
            "json_schema": parsed["json_schema"],
            "acp": parsed["acp"],
            "acp_transport": parsed["acp_transport"],
            "serve": parsed["serve"],
            "mcp": parsed["mcp"],
            "session_resume": parsed["session_resume"],
            "bypass_flag": parsed["bypass_flag"],
            "permission_modes": parsed["permission_modes"],
            "serve_auth_modes": parsed["serve_auth_modes"],
            "headless_tool_preauthorization": parsed["headless_tool_preauthorization"],
        },
        "probes": {"version": _public(version), "help": _public(help_run)},
    }


def probe_codebuddy_official(*, cli=None, node=None, timeout=120) -> dict:
    cli = cli or find_codebuddy_cli()
    node = node or _node_executable()
    if not cli or not node:
        return {"installed": False, "blocker": "CODEBUDDY_CLI_OR_NODE_NOT_FOUND"}
    version = run([node, cli, "-v"], timeout=90,
                  env_extra={"CODEBUDDY_DISABLE_AUTOUPDATE": "1"})
    help_run = run([node, cli, "--help"], timeout=timeout,
                   env_extra={"CODEBUDDY_DISABLE_AUTOUPDATE": "1"})
    parsed = parse_workbuddy_help(help_run.get("stdout") or "")
    return {
        "installed": True,
        "cli_path": cli,
        "sha256": sha256_file(cli),
        "version": _version_line(version),
        "models": parsed["models"],
        "model_source": "cli_help",
        "auth": {"state": "UNKNOWN", "login_status_confirmable": False},
        "capabilities": parsed,
        "probes": {"version": _public(version), "help": _public(help_run)},
    }


# ---------------------------------------------------------------------------
# Doubao CLI
# ---------------------------------------------------------------------------

def parse_doubao_auth_status(text: str) -> dict:
    """Classify login state without returning account identifiers."""
    lowered = (text or "").lower()
    if any(token in lowered for token in ("登录成功", "已登录", "logged in")):
        state = "LOGGED_IN"
    elif any(token in lowered for token in ("未登录", "not logged", "login required")):
        state = "NOT_LOGGED_IN"
    else:
        state = "UNKNOWN"
    return {"state": state, "detail": "redacted", "raw_length": len(text or "")}


def parse_doubao_model_list(lines) -> list:
    """Parse the JSON result line from ``doubao model list --json``.

    The CLI writes chatty log lines before the result envelope; only the
    envelope is consumed and no request/session identifier is retained.
    """
    if isinstance(lines, str):
        lines = lines.splitlines()
    for line in reversed([str(item) for item in (lines or [])]):
        if not line.startswith('{"type":"result"'):
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        result = payload.get("result") or {}
        models = result.get("models")
        if not isinstance(models, list):
            return []
        out = []
        for item in models:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            out.append({
                "model_id": str(item["id"]),
                "display_name": item.get("name"),
                "is_default": item.get("is_default") is True,
                "efforts": list(item.get("efforts") or []),
                "default_effort": item.get("default_effort"),
            })
        return out
    return []


def probe_doubao(*, exe=None, include_models=False, timeout=60) -> dict:
    exe = exe or os.environ.get("AGENTHUB_DOUBAO_EXE") or str(
        Path(os.environ.get("LOCALAPPDATA", "")) / "doubao_cli" / "app" / "current" / "doubao.exe"
    )
    if not exe or not Path(exe).is_file():
        return {"installed": False, "blocker": "DOUBAO_CLI_NOT_FOUND",
                "auth": {"state": "UNKNOWN", "login_status_confirmable": False}}
    version = run([exe, "--version"], timeout=20)
    auth = run([exe, "auth", "status"], timeout=30)
    help_run = run([exe, "--help"], timeout=40)
    acp_help = run([exe, "acp", "serve", "--help"], timeout=40)
    models = []
    model_probe = None
    if include_models:
        model_probe = run([exe, "model", "list", "--json"], timeout=timeout)
        models = parse_doubao_model_list(model_probe.get("stdout") or "")
    help_text = help_run.get("stdout") or ""
    return {
        "installed": True,
        "executable": exe,
        "sha256": sha256_file(exe),
        "version": _version_line(version),
        "auth": {**parse_doubao_auth_status(auth.get("stdout") or ""),
                 "method": "DOUBAO_ACCOUNT_LOGIN",
                 "login_status_confirmable": True,
                 "verified_by_real_request": False},
        "capabilities": {
            "headless": _flag_present(help_text, "-p"),
            "output_formats": ["text", "json", "stream-json"] if "stream-json" in help_text else [],
            "json_schema": "--json-schema" in help_text,
            "acp": "acp serve" in help_text or "--acp" in help_text,
            "serve": "--serve" in help_text,
            "session_resume": _flag_present(help_text, "--resume"),
            "service_start": "--service-start" in help_text,
            "model_list": "model list" in help_text,
            "mcp": "mcp" in help_text.lower(),
            "permission_modes": ["ask_always", "ask_risky", "always_allow"],
            "acp_permission_modes": ["default", "auto", "plan", "bypass_permissions"],
        },
        "models": models,
        "model_source": "doubao model list --json" if include_models else "NOT_PROBED",
        "probes": {"version": _public(version),
                   "help": _public(help_run), "acp_help": _public(acp_help)},
    }


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------

def _finding(code, severity, resource_id, message):
    return {"code": code, "severity": severity, "resource_id": resource_id, "message": message}


def doctor(document=None, probes=None, *, now=None) -> dict:
    document = document or descriptors.load()
    probes = probes or {}
    findings = []

    http = probes.get("local_http")
    if http is None:
        http = document["local_http_observations"] if not probes else []
    for item in http:
        if item.get("reachable") and item.get("eligibility") == "DO_NOT_INTEGRATE":
            findings.append(_finding(
                "UNSUPPORTED_CHANNEL_REACHABLE", "HIGH", item.get("label") or item.get("endpoint"),
                "Unsupported local HTTP channel is reachable; do not wire it into E02. %s"
                % (item.get("reason") or ""),
            ))

    for resource in document["resources"]:
        rid = resource["resource_id"]
        auth_state = str(resource["auth"].get("state") or "UNKNOWN").upper()
        if auth_state == "UNVERIFIED":
            findings.append(_finding("AUTH_UNVERIFIED", "MEDIUM", rid,
                                     "No real credential verification exists; automatic dispatch stays blocked."))
        if str(resource["quota"].get("remaining") or "UNKNOWN").upper() == "UNKNOWN":
            findings.append(_finding("QUOTA_UNKNOWN", "MEDIUM", rid,
                                     "Remaining quota is UNKNOWN; do not count or schedule against it."))
        if str(resource["quota"].get("query_support") or "UNKNOWN").upper() in {
                "NO_CLI_OR_API", "CONSOLE_ONLY", "UI_ONLY", "UNKNOWN"}:
            findings.append(_finding("NO_QUOTA_QUERY", "LOW", rid,
                                     "No supported machine-readable quota query was verified."))
        file_edit = str(resource["capabilities"].get("file_edit") or "UNKNOWN").upper()
        if file_edit.startswith("UNVERIFIED"):
            findings.append(_finding("FILE_EDIT_UNVERIFIED", "MEDIUM", rid,
                                     "File editing is advertised but not verified under a non-bypass policy."))
        if rid in {"workbuddy-cn-headless", "doubao-cli"}:
            findings.append(_finding("BYPASS_FLAG_AVAILABLE", "HIGH", rid,
                                     "The CLI exposes -y / always_allow / bypass_permissions; AgentHub must never set them."))
        if rid == "workbuddy-cn-headless":
            findings.append(_finding("MODEL_ID_DRIFT", "MEDIUM", rid,
                                     "2.185.0 help lists concrete model IDs; the installed 2.188.0 help lists aliases. Resolve models.json before pinning."))
        if rid == "doubao-cli":
            findings.append(_finding("REAL_REQUEST_NOT_VERIFIED", "MEDIUM", rid,
                                     "Login is locally confirmed, but no -p or ACP request has verified tool behavior or usage."))

    workbuddy = probes.get("workbuddy") or {}
    codebuddy = probes.get("codebuddy") or {}
    for label, package in (("workbuddy", workbuddy), ("codebuddy", codebuddy)):
        version = str(package.get("version") or "")
        if version and version != LATEST_DOC_VERSION:
            findings.append(_finding("VERSION_DRIFT", "LOW", label,
                                     "Installed %s is older than the observed docs release %s."
                                     % (version, LATEST_DOC_VERSION)))

    findings.append(_finding("NO_REAL_MODEL_REQUEST", "INFO", "r17-e06",
                             "This round sent no model request; every acceptance still requires one bounded, evidenced run."))

    counts = {}
    for item in findings:
        counts[item["severity"]] = counts.get(item["severity"], 0) + 1
    high = counts.get("HIGH", 0)
    medium = counts.get("MEDIUM", 0)
    status = "BLOCKED" if high else ("NOT_READY" if medium else "READY_FOR_ACCEPTANCE")
    return {
        "schema": SCHEMA,
        "generated_at": now or utc_now(),
        "status": status,
        "integration_ready": False,
        "safe_to_enable": False,
        "counts": counts,
        "findings": findings,
        "probe_summary": {
            "local_http_reachable": sum(1 for item in http if item.get("reachable")),
            "local_http_unsupported": sum(1 for item in http
                                          if item.get("reachable") and item.get("eligibility") == "DO_NOT_INTEGRATE"),
            "workbuddy_version": workbuddy.get("version"),
            "codebuddy_version": codebuddy.get("version"),
            "doubao_version": (probes.get("doubao") or {}).get("version"),
            "doubao_models": len((probes.get("doubao") or {}).get("models") or []),
        },
    }


def build_report(*, include_models=False, include_http=True, include_cli=True) -> dict:
    probes = {}
    if include_http:
        probes["local_http"] = probe_local_http()
    if include_cli:
        probes["workbuddy"] = probe_workbuddy()
        probes["codebuddy"] = probe_codebuddy_official()
        probes["doubao"] = probe_doubao(include_models=include_models)
    report = doctor(probes=probes)
    report["probes"] = probes
    return report


def _print_human(report: dict):
    print("status=%s integration_ready=%s safe_to_enable=%s"
          % (report["status"], report["integration_ready"], report["safe_to_enable"]))
    for key, value in report.get("probe_summary", {}).items():
        print("%s=%s" % (key, value))
    print("findings:")
    for item in report["findings"]:
        print("  [%s] %s %s: %s" % (item["severity"], item["code"], item["resource_id"], item["message"]))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only R17-E06 domestic resource doctor.")
    parser.add_argument("--json", action="store_true", help="emit the full JSON report")
    parser.add_argument("--models", action="store_true", help="also run read-only doubao model list")
    parser.add_argument("--no-http", action="store_true", help="skip local HTTP probes")
    parser.add_argument("--no-cli", action="store_true", help="skip CLI version/help probes")
    parser.add_argument("--write", help="write the JSON report to this path")
    args = parser.parse_args(argv)

    report = build_report(include_models=args.models,
                          include_http=not args.no_http,
                          include_cli=not args.no_cli)
    if args.write:
        target = Path(args.write)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_human(report)
        if args.write:
            print("WROTE %s" % args.write)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())