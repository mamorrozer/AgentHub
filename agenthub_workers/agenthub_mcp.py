#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ultra-thin stdio JSON-RPC 2.0 MCP server for AgentHub cross-model review.

Exposes exactly four cohesive tools so external AI agents (Antigravity, Claude,
Cursor, Codex) can check readiness/leases, trigger a bounded git-diff cross-model
review, and read the resulting review report without bypassing AgentHub's
fail-closed Host Trust, project policy, quota, or Ed25519 owner-lease gates.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for _p in (
    str(ROOT),
    str(ROOT / "src"),
    str(ROOT / "client_integration" / "src"),
    str(ROOT / "antigravity" / "src"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from agenthub_workers import git_context, owner_lease, provider_cli, trust_policy  # noqa: E402
from agenthub_workers.manifest import (  # noqa: E402
    MAX_ARTIFACT_BYTES,
    ManifestError,
    _no_link_components,
    _regular_file,
    _safe_relpath,
    _sensitive,
)
from agenthub_workers.storage import sha256_file  # noqa: E402

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = (
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
    "2025-11-25",
)
SERVER_INFO = {"name": "agenthub-mcp", "version": "0.5.2-ergonomics"}

HEADLESS_TOOL_GUARDRAIL = (
    "Use ONLY built-in read_file and write_to_file. "
    "Do NOT call any mcp_* tools, search tools, or run_command."
)

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "ah_status",
        "description": (
            "Read-only check of AgentHub Host Trust, pinned providers, active owner "
            "session leases, and optional project readiness (0 model requests)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {
                    "type": "string",
                    "description": "Optional project root directory path to inspect.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "ah_authorize_check",
        "description": (
            "Strictly read-only check of whether a project has valid Host Trust, "
            "project policy, worker profile, active Ed25519 owner lease, and launch "
            "budget for a provider/model. Never grants leases or mutates state (0 model requests)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Target project root directory."},
                "provider": {
                    "type": "string",
                    "enum": ["antigravity-cli", "codex"],
                    "default": "antigravity-cli",
                },
                "model": {
                    "type": "string",
                    "default": "claude-sonnet-5-5-medium",
                },
                "operation_kind": {
                    "type": "string",
                    "enum": ["readonly_review", "coding"],
                    "default": "readonly_review",
                },
            },
            "required": ["project"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ah_review_git_diff",
        "description": (
            "Auto-discover git diff files and local #include/import header dependencies, "
            "enforce fail-closed owner lease & budget authorization, and run an independent "
            "cross-model review writing a structured report inside the project."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Target git project root directory."},
                "base_ref": {
                    "type": "string",
                    "description": "Optional git base ref or range (default: auto working tree or HEAD~1..HEAD).",
                },
                "focus": {
                    "type": "string",
                    "description": "Optional review focus instructions.",
                },
                "extra_inputs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional extra project-relative input file paths.",
                },
                "review_artifact": {
                    "type": "string",
                    "default": "outputs/review_report.md",
                    "description": "Project-relative path for the generated review report.",
                },
                "provider": {
                    "type": "string",
                    "enum": ["antigravity-cli", "codex"],
                    "default": "antigravity-cli",
                },
                "model": {
                    "type": "string",
                    "default": "claude-sonnet-5-5-medium",
                },
                "max_files": {
                    "type": "integer",
                    "default": 24,
                    "minimum": 1,
                    "maximum": 100,
                },
                "max_total_bytes": {
                    "type": "integer",
                    "default": 524288,
                    "minimum": 1024,
                    "maximum": 8388608,
                },
                "include_deps": {"type": "boolean", "default": True},
                "timeout": {
                    "type": "integer",
                    "default": 180,
                    "minimum": 1,
                    "maximum": 600,
                },
                "dry_run": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, verify authorization and return discovered context without calling any model.",
                },
            },
            "required": ["project"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ah_read_review_report",
        "description": (
            "Read-only reader for a project-relative review report (e.g. outputs/review_report.md) "
            "with symlink/traversal protection, truncation, and severity counts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Target project root directory."},
                "report_path": {
                    "type": "string",
                    "default": "outputs/review_report.md",
                },
                "max_chars": {
                    "type": "integer",
                    "default": 24000,
                    "minimum": 256,
                    "maximum": 65536,
                },
            },
            "required": ["project"],
            "additionalProperties": False,
        },
    },
]


def _ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
        "structuredContent": payload,
        "isError": False,
    }


def _fail(code: str, message: str) -> dict[str, Any]:
    payload = {"ok": False, "error": {"code": code, "message": message}}
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "structuredContent": payload,
        "isError": True,
    }


def _client_key_for(provider: str) -> str:
    prov = str(provider or "").strip()
    if prov == "antigravity-cli":
        return "antigravity"
    if prov == "codex":
        return "codex"
    raise ValueError(f"UNSUPPORTED_PROVIDER: {provider!r}")


def _resolve_project_dir(raw_project: Any) -> Path:
    if not isinstance(raw_project, str) or not raw_project.strip():
        raise ValueError("PROJECT_REQUIRED: 'project' must be a non-empty directory path")
    proj = Path(raw_project.strip()).expanduser().resolve()
    if not proj.is_dir():
        raise FileNotFoundError(f"PROJECT_NOT_FOUND: {proj}")
    return proj


def _build_review_prompt(
    ctx: dict[str, Any],
    review_artifact: str,
    focus: str | None,
) -> str:
    changed = ", ".join(ctx.get("changed_files") or []) or "(none)"
    deps = ", ".join(ctx.get("dependency_files") or []) or "(none)"
    explicit = ", ".join(ctx.get("explicit_inputs") or []) or "(none)"
    lines = [
        HEADLESS_TOOL_GUARDRAIL,
        "",
        f"Conduct an independent senior engineering code review and write your findings to `{review_artifact}`.",
        "",
        f"Git diff mode: {ctx.get('mode')} (base_ref={ctx.get('base_ref')})",
        f"Changed files: {changed}",
        f"Auto-discovered local header/interface dependencies: {deps}",
    ]
    if ctx.get("explicit_inputs"):
        lines.append(f"Explicit extra inputs: {explicit}")
    if ctx.get("diff_stat"):
        lines.extend(["", "Git diff stat:", str(ctx["diff_stat"])[:1500]])
    if focus and focus.strip():
        lines.extend(["", f"Review focus: {focus.strip()}"])
    lines.extend([
        "",
        "Output requirements:",
        f"- Write the complete review strictly to `{review_artifact}` using `write_to_file`.",
        "- Group findings by severity (`High`, `Medium`, `Low`), numbered sequentially.",
        "- Cite exact file paths, symbols/lines, root cause, and concrete fix recommendations.",
        "- If no defects are found, explicitly state `No High/Medium/Low findings` and summarize verified invariants.",
    ])
    return "\n".join(lines)


def _summarize_report(content: str) -> dict[str, Any]:
    lines = content.splitlines()
    high = len(re.findall(r"(?im)\bhigh\b", content))
    medium = len(re.findall(r"(?im)\bmedium\b", content))
    low = len(re.findall(r"(?im)\blow\b", content))
    return {
        "lines": len(lines),
        "severity_counts": {
            "high": high,
            "medium": medium,
            "low": low,
        },
    }


def _handle_ah_status(args: dict[str, Any]) -> dict[str, Any]:
    raw_proj = args.get("project")
    proj_str = str(_resolve_project_dir(raw_proj)) if raw_proj else None
    doc = provider_cli.cmd_doctor(argparse.Namespace(project=proj_str))
    leases = owner_lease.list_leases()
    trust_roots = trust_policy.list_trust_roots()
    return _ok({
        "schema": "agenthub.mcp.status/1",
        "ok": True,
        "read_only": True,
        "host_trust": doc.get("host_trust"),
        "providers": doc.get("providers"),
        "project": doc.get("project"),
        "leases": leases,
        "trust_roots": trust_roots,
        "next_steps": doc.get("next_steps"),
        "model_requests": 0,
    })


def _handle_ah_authorize_check(args: dict[str, Any]) -> dict[str, Any]:
    proj = _resolve_project_dir(args.get("project"))
    provider = str(args.get("provider") or "antigravity-cli").strip()
    client_key = _client_key_for(provider)
    model = str(args.get("model") or "claude-sonnet-5-5-medium").strip()
    operation_kind = str(args.get("operation_kind") or "readonly_review").strip().lower()
    if operation_kind not in ("readonly_review", "coding"):
        operation_kind = "readonly_review"
    status = provider_cli.inspect_project_authorization(
        proj, provider, client_key, model, operation_kind=operation_kind
    )
    lease = status.get("lease") or {}
    troot = status.get("trust_root") or {}
    return _ok({
        "schema": "agenthub.mcp.authorize-check/1",
        "ok": True,
        "read_only": True,
        "authorized": status["authorized"],
        "auth_tier": status.get("auth_tier"),
        "auth_source": status.get("auth_source"),
        "reason_code": status["reason_code"],
        "blockers": status["blockers"],
        "project": str(proj),
        "provider": provider,
        "model": model,
        "operation_kind": operation_kind,
        "gates": {
            "prerequisites_ok": status["prerequisites_ok"],
            "policy_ok": status["policy_ok"],
            "worker_ok": status["worker_ok"],
            "lease_ok": status["lease_ok"],
            "budget_ok": status["budget_ok"],
        },
        "lease": {
            "lease_id": lease.get("lease_id"),
            "expires_at": lease.get("expires_at"),
            "allowed_providers": lease.get("allowed_providers"),
        } if lease else None,
        "trust_root": {
            "root_id": troot.get("root_id"),
            "root_dir": troot.get("root_dir"),
            "daily_auto_limit": troot.get("daily_auto_limit"),
        } if troot else None,
        "daily_budget": status.get("daily_budget"),
        "budget": status["budget"],
        "owner_action_command": status["owner_action_command"],
        "model_requests": 0,
    })


def _handle_ah_review_git_diff(args: dict[str, Any]) -> dict[str, Any]:
    proj = _resolve_project_dir(args.get("project"))
    provider = str(args.get("provider") or "antigravity-cli").strip()
    client_key = _client_key_for(provider)
    model = str(args.get("model") or "claude-sonnet-5-5-medium").strip()

    raw_artifact = args.get("review_artifact") or "outputs/review_report.md"
    review_artifact = _safe_relpath(raw_artifact)
    if not review_artifact or _sensitive(review_artifact):
        raise ValueError(f"INVALID_REVIEW_ARTIFACT: {raw_artifact!r}")

    timeout = int(args.get("timeout", 180))
    if not 1 <= timeout <= 600:
        raise ValueError("timeout must be between 1 and 600 seconds")
    max_files = int(args.get("max_files", git_context.DEFAULT_MAX_FILES))
    max_total_bytes = int(args.get("max_total_bytes", git_context.DEFAULT_MAX_TOTAL_BYTES))
    include_deps = bool(args.get("include_deps", True))
    dry_run = bool(args.get("dry_run", False))
    base_ref = args.get("base_ref")
    if base_ref is not None:
        base_ref = str(base_ref)
    extra_inputs = args.get("extra_inputs")
    if extra_inputs is not None and not isinstance(extra_inputs, list):
        raise ValueError("extra_inputs must be a list of project-relative strings")
    focus = args.get("focus")
    if focus is not None:
        focus = str(focus)

    auth = provider_cli.inspect_project_authorization(
        proj,
        provider,
        client_key,
        model,
        operation_kind="readonly_review",
        expected_artifacts=[review_artifact],
    )
    if not auth["authorized"]:
        return _ok({
            "schema": "agenthub.mcp.review-git-diff/1",
            "ok": False,
            "status": "BLOCKED",
            "auth_tier": auth.get("auth_tier"),
            "auth_source": auth.get("auth_source"),
            "reason_code": auth["reason_code"],
            "reason_detail": (
                "Fail-closed: owner authorization, active lease, or trust-root Tier 0/1 allowance is missing. "
                "Ask the local owner to authorize or add a trust-root in an interactive terminal."
            ),
            "blockers": auth["blockers"],
            "owner_action_command": auth["owner_action_command"],
            "daily_budget": auth.get("daily_budget"),
            "budget": auth["budget"],
            "model_requests": 0,
        })

    ctx = git_context.collect_git_diff_context(
        proj,
        base_ref=base_ref,
        explicit_inputs=[str(x) for x in (extra_inputs or [])],
        include_deps=include_deps,
        max_files=max_files,
        max_total_bytes=max_total_bytes,
    )
    if not ctx["inputs"]:
        return _ok({
            "schema": "agenthub.mcp.review-git-diff/1",
            "ok": False,
            "status": "BLOCKED",
            "reason_code": "GIT_DIFF_EMPTY",
            "reason_detail": "No changed files or explicit inputs found for review.",
            "git_context": ctx,
            "model_requests": 0,
        })

    if dry_run:
        return _ok({
            "schema": "agenthub.mcp.review-git-diff/1",
            "ok": True,
            "status": "DRY_RUN",
            "auth_tier": auth.get("auth_tier"),
            "auth_source": auth.get("auth_source"),
            "project": str(proj),
            "provider": provider,
            "model": model,
            "review_artifact": review_artifact,
            "git_context": ctx,
            "daily_budget": auth.get("daily_budget"),
            "budget": auth["budget"],
            "model_requests": 0,
        })

    prompt_text = _build_review_prompt(ctx, review_artifact, focus)
    run_res = provider_cli._execute_single_run(
        project=proj,
        provider=provider,
        client_key=client_key,
        model=model,
        effort=None,
        prompt_text=prompt_text,
        input_relpaths=list(ctx["inputs"]),
        expected_artifacts=[review_artifact],
        timeout=timeout,
        step_id="mcp_git_diff_review",
        plan_id="agenthub_mcp_review",
        operation_kind="readonly_review",
    )
    ok = run_res.get("status") == "RESULT_READY"
    return _ok({
        "schema": "agenthub.mcp.review-git-diff/1",
        "ok": ok,
        "status": run_res.get("status"),
        "auth_tier": auth.get("auth_tier"),
        "auth_source": auth.get("auth_source"),
        "reason_code": run_res.get("reason_code"),
        "reason_detail": run_res.get("reason_detail"),
        "detail": run_res.get("detail") or run_res.get("reason_detail"),
        "stderr_tail": run_res.get("stderr_tail") or "",
        "project": str(proj),
        "provider": provider,
        "requested_model": model,
        "reported_model": run_res.get("reported_model"),
        "model_match": run_res.get("model_match"),
        "attempt_id": run_res.get("attempt_id"),
        "run_id": run_res.get("run_id"),
        "review_artifact": review_artifact,
        "artifacts": run_res.get("artifacts"),
        "budget_after": run_res.get("budget_after"),
        "git_context": ctx,
        "model_requests": 1,
    })


def _handle_ah_read_review_report(args: dict[str, Any]) -> dict[str, Any]:
    proj = _resolve_project_dir(args.get("project"))
    raw_path = args.get("report_path") or "outputs/review_report.md"
    rel = _safe_relpath(raw_path)
    if not rel:
        raise ManifestError(f"INVALID_REPORT_PATH: {raw_path!r}")
    if _sensitive(rel):
        raise ManifestError("SENSITIVE_PATH_REFUSED")

    max_chars = int(args.get("max_chars", 24000))
    if not 256 <= max_chars <= 65536:
        raise ValueError("max_chars must be between 256 and 65536")

    candidate = proj / rel
    resolved = _no_link_components(candidate, proj)
    if not _regular_file(resolved):
        raise FileNotFoundError(f"REPORT_NOT_FOUND: {rel}")
    size = resolved.stat().st_size
    if size > MAX_ARTIFACT_BYTES:
        raise ManifestError("REPORT_TOO_LARGE: exceeds 4 MiB limit")
    if git_context._is_binary_file(resolved):
        raise ManifestError("BINARY_REPORT_REFUSED")

    text = resolved.read_text(encoding="utf-8", errors="replace")
    truncated = len(text) > max_chars
    shown = text[:max_chars] if truncated else text
    return _ok({
        "schema": "agenthub.mcp.read-review-report/1",
        "ok": True,
        "read_only": True,
        "project": str(proj),
        "report_path": rel,
        "sha256": sha256_file(resolved),
        "bytes": size,
        "truncated": truncated,
        "content": shown,
        "summary": _summarize_report(text),
        "model_requests": 0,
    })


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    args = arguments if isinstance(arguments, dict) else {}
    try:
        with contextlib.redirect_stdout(sys.stderr):
            if name == "ah_status":
                return _handle_ah_status(args)
            if name == "ah_authorize_check":
                return _handle_ah_authorize_check(args)
            if name == "ah_review_git_diff":
                return _handle_ah_review_git_diff(args)
            if name == "ah_read_review_report":
                return _handle_ah_read_review_report(args)
            return _fail("UNKNOWN_TOOL", f"Unknown tool: {name}")
    except Exception as exc:
        return _fail(type(exc).__name__, str(exc))


def _force_utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8")
        except (ValueError, OSError):
            pass


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdio()
    parser = argparse.ArgumentParser(description="AgentHub Thin Stdio MCP Server")
    parser.parse_args(argv)
    shutdown_requested = False

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        if not isinstance(req, dict):
            continue
        if "id" not in req or req.get("id") is None:
            if req.get("method") == "notifications/shutdown":
                break
            continue

        req_id = req["id"]
        method = req.get("method")
        params = req.get("params") if isinstance(req.get("params"), dict) else {}

        if method == "initialize":
            proto = str(params.get("protocolVersion") or PROTOCOL_VERSION)
            if proto not in SUPPORTED_PROTOCOL_VERSIONS:
                proto = PROTOCOL_VERSION
            result: dict[str, Any] = {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": dict(SERVER_INFO),
                "instructions": (
                    "AgentHub Thin MCP: check host/lease status (ah_status, ah_authorize_check), "
                    "run bounded cross-model git-diff reviews (ah_review_git_diff), and read review "
                    "reports (ah_read_review_report). Fail-closed: never bypasses owner leases."
                ),
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOL_DEFINITIONS}
        elif method == "resources/list":
            result = {"resources": []}
        elif method == "prompts/list":
            result = {"prompts": []}
        elif method == "tools/call":
            tool_name = params.get("name")
            if not isinstance(tool_name, str):
                result = _fail("INVALID_TOOL_NAME", "name must be a string")
            else:
                result = call_tool(tool_name, params.get("arguments") or {})
        elif method == "shutdown":
            result = {"status": "shutting_down"}
            shutdown_requested = True
        else:
            err = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
            sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        sys.stdout.write(
            json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}, ensure_ascii=False) + "\n"
        )
        sys.stdout.flush()
        if shutdown_requested:
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
