#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ultra-thin stdio JSON-RPC 2.0 MCP server for AgentHub cross-model review.

Exposes bounded project tools so external AI agents (Antigravity, Claude,
Cursor, Codex) can check readiness/leases, trigger a bounded git-diff cross-model
review, and read the resulting review report without bypassing AgentHub's
fail-closed Host Trust, project policy, quota, or Ed25519 owner-lease gates.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
for _p in (
    str(ROOT),
    str(ROOT / "src"),
    str(ROOT / "adapters" / "client_integration" / "src"),
    str(ROOT / "adapters" / "antigravity" / "src"),
    str(ROOT / "client_integration" / "src"),
    str(ROOT / "antigravity" / "src"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from agenthub_orchestration import execution_resources, mcp_runtime
from agenthub_orchestration.contracts import ContractValidationError
from agenthub_orchestration.authority import authority_block
from agenthub_orchestration.mcp_runtime import Invocation
from agenthub_orchestration.host_profile import ProductHostProfile
from agenthub_workers import fs_security, git_context, host_trust, model_routing, owner_lease, provider_cli, trust_policy  # noqa: E402
from agenthub_workers.manifest import (  # noqa: E402
    MAX_ARTIFACT_BYTES,
    ManifestError,
    _no_link_components,
    _regular_file,
    _safe_relpath,
    _sensitive,
)
from agenthub_workers.storage import atomic_write_json, read_json, sha256_file, utc_now  # noqa: E402

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = (
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
    "2025-11-25",
)
SERVER_INFO = {"name": "agenthub-mcp", "version": "0.6.0-cost-router"}

HEADLESS_TOOL_GUARDRAIL = (
    "Use ONLY built-in read_file and write_to_file. "
    "Do NOT call any mcp_* tools, search tools, or run_command."
)

_BUILTIN_LOCAL_CHECK_COMMANDS = frozenset({
    "pytest", "ctest", "cmake", "ninja", "make", "mingw32-make", "nmake", "msbuild",
    "cargo", "go", "npm", "pnpm", "yarn", "npx", "tsc", "eslint", "vitest", "jest",
    "ruff", "mypy", "flake8", "black", "clang-tidy", "cppcheck",
    "python", "python3", "py", "dotnet", "mvn", "gradle", "git",
})
_HARD_DENIED_COMMANDS = frozenset({
    "rm", "rmdir", "del", "erase", "format", "mkfs", "dd", "shutdown", "reboot",
    "cmd", "powershell", "pwsh", "bash", "sh", "zsh", "fish", "wsl",
    "curl", "wget", "iwr", "invoke-webrequest", "ssh", "scp", "sftp", "ftp",
    "nc", "ncat", "certutil", "bitsadmin", "reg", "regedit", "sc", "net", "netsh",
    "schtasks", "taskkill", "icacls", "takeown", "chmod", "chown", "sudo", "su",
    "git-receive-pack",
})
_SAFE_PYTHON_MODULES = frozenset({
    "pytest", "unittest", "compileall", "py_compile", "ruff", "mypy",
    "flake8", "black", "isort", "doctest", "pip",
})
_SAFE_GIT_SUBCOMMANDS = frozenset({"status", "diff", "log", "show", "rev-parse"})
_SHELL_META_RE = re.compile(r"[;&|`><\n\r\x00]|\$\(")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")

_ASYNC_TASKS_LOCK = threading.Lock()
_ASYNC_TASKS: dict[tuple[Path, str], dict[str, Any]] = {}

# Selected once by the process entry point. The product ``main`` always sets a
# ProductHostProfile; only the separate E03 launcher passes a synthetic profile.
# JSON-RPC params are never consulted here.
_HOST_PROFILE = None


def active_host_profile():
    global _HOST_PROFILE
    if _HOST_PROFILE is None:
        _HOST_PROFILE = ProductHostProfile()
    return _HOST_PROFILE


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
        "name": "ah_execution_resources",
        "description": (
            "Read-only discovery of AgentHub execution resources (Agent Runtime, "
            "Model-only, Manual handoff, Local) with readiness and blockers. "
            "Discovery never implies authorization or execution (0 model requests)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Target project root directory."},
                "execution_class": {
                    "type": "string",
                    "enum": ["AGENT_RUNTIME", "MODEL_ONLY", "MANUAL_HANDOFF", "LOCAL"],
                    "description": "Optional class filter.",
                },
                "client_id": {"type": "string"},
                "include_unbound": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include declared runtimes that have no model binding yet.",
                },
            },
            "required": ["project"],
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
                    "default": "antigravity-cli",
                    "description": "Registry client id, e.g. codex, antigravity-cli, workbuddy-cn, workbuddy-cn-http, deepseek.",
                },
                "model": {
                    "type": "string",
                    "default": "claude-sonnet-5-5-medium",
                },
                "execution_class": {
                    "type": "string",
                    "enum": ["AGENT_RUNTIME", "MODEL_ONLY", "MANUAL_HANDOFF", "LOCAL"],
                },
                "service_id": {"type": "string"},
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
                    "enum": ["auto", "antigravity-cli", "codex"],
                    "default": "auto",
                },
                "model": {
                    "type": "string",
                    "default": "auto",
                },
                "risk": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "critical"],
                    "default": "low",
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
                "dep_summary_mode": {
                    "type": "string",
                    "enum": ["summary", "full"],
                    "default": "summary",
                    "description": "Summarize 2-hop dependencies to signatures by default to save quota.",
                },
                "force_refresh": {
                    "type": "boolean",
                    "default": False,
                    "description": "Bypass local fingerprint review cache and force a fresh model review.",
                },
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
                "severity_filter": {
                    "type": "string",
                    "enum": ["all", "high", "high_medium", "medium", "low"],
                    "default": "all",
                    "description": "Filter findings by severity (e.g. 'high_medium' returns only High/Medium sections/items).",
                },
            },
            "required": ["project"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ah_run_local_check",
        "description": (
            "Run a bounded, allowlisted local test/build command inside a project (0 model tokens). "
            "Blocks path traversal and dangerous commands; returns exit code plus a slimmed failure/error summary."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Target project root directory."},
                "command": {
                    "oneOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    ],
                    "description": "Allowlisted test/build command (e.g. 'pytest -q' or ['ctest', '--output-on-failure']).",
                },
                "subdir": {
                    "type": "string",
                    "description": "Optional project-relative working subdirectory.",
                },
                "allowed_commands": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional extra safe bare executable names to allowlist for this check.",
                },
                "timeout": {"type": "integer", "default": 120, "minimum": 1, "maximum": 600},
                "max_chars": {"type": "integer", "default": 4000, "minimum": 256, "maximum": 32000},
            },
            "required": ["project", "command"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ah_dispatch_task",
        "description": (
            "Dispatch a bounded coding, test-authoring, or targeted-fix task to an AgentHub worker, "
            "reusing trust-root Tier 1 prompt-free authorization and --from-git-diff context discovery."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Target project root directory."},
                "prompt": {"type": "string", "description": "Task instructions for the worker."},
                "expected_artifacts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 0,
                    "description": "Project-relative file paths expected to be created or modified. Empty for MODEL_ONLY.",
                },
                "task_kind": {
                    "type": "string",
                    "enum": ["coding", "add_tests", "targeted_fix", "docs", "format", "log_summary", "analysis"],
                    "default": "coding",
                },
                "risk": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "critical"],
                    "default": "low",
                },
                "inputs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional explicit project-relative input file paths.",
                },
                "from_git_diff": {"type": "boolean", "default": True},
                "base_ref": {"type": "string"},
                "include_deps": {"type": "boolean", "default": True},
                "dep_summary_mode": {
                    "type": "string",
                    "enum": ["summary", "full"],
                    "default": "summary",
                },
                "max_files": {"type": "integer", "default": 24, "minimum": 1, "maximum": 100},
                "max_total_bytes": {"type": "integer", "default": 524288, "minimum": 1024, "maximum": 8388608},
                "provider": {
                    "type": "string",
                    "default": "auto",
                    "description": "auto (legacy router) or any registry client id such as workbuddy-cn, workbuddy-cn-http, deepseek.",
                },
                "model": {"type": "string", "default": "auto"},
                "service_id": {"type": "string"},
                "execution_class": {
                    "type": "string",
                    "enum": ["AGENT_RUNTIME", "MODEL_ONLY", "MANUAL_HANDOFF", "LOCAL"],
                    "description": "Optional explicit class; omitted derives it from the adapter declaration.",
                },
                "output_schema": {
                    "type": "object",
                    "description": "Optional JSON Schema for MODEL_ONLY structured output.",
                },
                "effort": {"type": "string", "enum": ["low", "medium", "high"]},
                "precheck_command": {
                    "oneOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    ],
                    "description": "Optional 0-Token local check run before invoking the model.",
                },
                "precheck_subdir": {"type": "string"},
                "precheck_timeout": {"type": "integer", "default": 120, "minimum": 1, "maximum": 600},
                "precheck_max_chars": {"type": "integer", "default": 3000, "minimum": 256, "maximum": 32000},
                "timeout": {"type": "integer", "default": 180, "minimum": 1, "maximum": 600},
                "dry_run": {"type": "boolean", "default": False},
            },
            "required": ["project", "prompt", "expected_artifacts"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ah_workflow_run",
        "description": (
            "Launch an asynchronous multi-stage AgentHub workflow (implement -> local verify -> "
            "independent review -> optional auto-repair) and immediately return run_id for polling via ah_task_status."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Target project root directory."},
                "prompt": {"type": "string"},
                "expected_artifacts": {"type": "array", "items": {"type": "string"}},
                "inputs": {"type": "array", "items": {"type": "string"}},
                "from_git_diff": {"type": "boolean", "default": True},
                "base_ref": {"type": "string"},
                "include_deps": {"type": "boolean", "default": True},
                "dep_summary_mode": {
                    "type": "string",
                    "enum": ["summary", "full"],
                    "default": "summary",
                },
                "max_files": {"type": "integer", "default": 24, "minimum": 1, "maximum": 100},
                "max_total_bytes": {"type": "integer", "default": 524288, "minimum": 1024, "maximum": 8388608},
                "review_only": {"type": "boolean", "default": False},
                "review_artifact": {"type": "string", "default": "outputs/review_report.md"},
                "review_focus": {"type": "string"},
                "verify_cmd": {"type": "string"},
                "verify_timeout": {"type": "integer", "default": 120, "minimum": 1, "maximum": 600},
                "auto_repair": {"type": "boolean", "default": False},
                "escalation_threshold": {"type": "integer", "default": 2, "minimum": 1, "maximum": 5},
                "task_kind": {
                    "type": "string",
                    "enum": ["coding", "add_tests", "targeted_fix", "docs", "format", "log_summary"],
                    "default": "coding",
                },
                "risk": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "critical"],
                    "default": "low",
                },
                "provider": {
                    "type": "string",
                    "enum": ["auto", "antigravity-cli", "codex"],
                    "default": "auto",
                },
                "implement_model": {"type": "string", "default": "auto"},
                "review_model": {"type": "string", "default": "auto"},
                "effort": {"type": "string", "enum": ["low", "medium", "high"]},
                "precheck_command": {
                    "oneOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    ],
                    "description": "Optional 0-Token local check run before launching the workflow.",
                },
                "precheck_subdir": {"type": "string"},
                "precheck_timeout": {"type": "integer", "default": 120, "minimum": 1, "maximum": 600},
                "precheck_max_chars": {"type": "integer", "default": 3000, "minimum": 256, "maximum": 32000},
                "timeout": {"type": "integer", "default": 180, "minimum": 1, "maximum": 600},
                "dry_run": {"type": "boolean", "default": False},
            },
            "required": ["project"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ah_task_status",
        "description": (
            "Read-only status and result retrieval for dispatch, parallel and workflow runs. "
            "Returns stage progress, completion status, and final report path."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {
                    "type": "string",
                    "description": "run_id returned by ah_dispatch_task, ah_parallel_dispatch or ah_workflow_run. Omit to list recent runs.",
                },
                "include_stages": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
    },
]


from agenthub_workers import parallel_dispatch  # noqa: E402

TOOL_DEFINITIONS.append(parallel_dispatch.definition(next(
    t["inputSchema"] for t in TOOL_DEFINITIONS if t["name"] == "ah_dispatch_task"
)))

# R17-E05: the lightweight entry exposes the same durable async job operations
# as the governed Controller entry.  Both call agenthub_orchestration.mcp_jobs.
from agenthub_orchestration.mcp_jobs import definitions as _async_job_definitions  # noqa: E402

TOOL_DEFINITIONS.extend(_async_job_definitions("ah_job_", include_legacy=False))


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
    dep_summary_block = git_context.format_dependency_summaries(ctx)
    if dep_summary_block:
        lines.extend(["", dep_summary_block])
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


def _handle_ah_job(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """R17-E05 lightweight entry: same service and result shape as Controller."""
    from agenthub_orchestration import mcp_jobs

    try:
        payload = mcp_jobs.call(name, args, prefix="ah_job_",
                                default_role="WORKER", allow_legacy=False)
    except Exception as exc:  # noqa: BLE001 - a host/config bug must be visible
        return _fail(getattr(exc, "code", "JOB_UNAVAILABLE"), str(exc)[:300])
    response = _ok(payload)
    response["isError"] = not bool(payload.get("ok"))
    return response


def _handle_ah_status(args: dict[str, Any]) -> dict[str, Any]:
    from . import agy_quota

    raw_proj = args.get("project")
    proj_str = str(_resolve_project_dir(raw_proj)) if raw_proj else None
    doc = provider_cli.cmd_doctor(argparse.Namespace(project=proj_str))
    leases = owner_lease.list_leases()
    trust_roots = trust_policy.list_trust_roots()
    live_quota = agy_quota.get_live_quota()
    return _ok({
        "schema": "agenthub.mcp.status/1",
        "ok": True,
        "read_only": True,
        "host_trust": doc.get("host_trust"),
        "providers": doc.get("providers"),
        "project": doc.get("project"),
        "leases": leases,
        "trust_roots": trust_roots,
        "live_quota": live_quota,
        "next_steps": doc.get("next_steps"),
        "model_requests": 0,
    })


def _handle_ah_execution_resources(args: dict[str, Any]) -> dict[str, Any]:
    proj = _resolve_project_dir(args.get("project"))
    snapshot = active_host_profile().bindings()
    view = execution_resources.discover(snapshot)
    wanted = str(args.get("execution_class") or "").strip().upper()
    client = str(args.get("client_id") or "").strip()
    include_unbound = args.get("include_unbound", True)
    rows = []
    for row in view["resources"]:
        if wanted and row.get("execution_class") != wanted:
            continue
        if client and row.get("client_id") != client:
            continue
        if include_unbound is False and row.get("model_binding") != "BOUND":
            continue
        rows.append(execution_resources.resource_public(row))
    return _ok({
        "schema": "agenthub.mcp.execution-resources/1",
        "ok": True,
        "read_only": True,
        "project": str(proj),
        "resources": rows,
        "counts": view["counts"],
        "public_defaults": view["public_defaults"],
        "model_requests": 0,
    })


def _handle_ah_authorize_check(args: dict[str, Any]) -> dict[str, Any]:
    proj = _resolve_project_dir(args.get("project"))
    provider = str(args.get("provider") or "antigravity-cli").strip()
    if provider not in {"antigravity-cli", "codex"} or args.get("execution_class") \
            or args.get("service_id"):
        return _handle_ah_authorize_unified(args)
    client_key = _client_key_for(provider)
    model = str(args.get("model") or "claude-sonnet-5-5-medium").strip()
    operation_kind = str(args.get("operation_kind") or "readonly_review").strip().lower()
    if operation_kind not in ("readonly_review", "coding"):
        operation_kind = "readonly_review"
    status = provider_cli.inspect_project_authorization(
        proj, provider, client_key, model, operation_kind=operation_kind
    )
    invocation = Invocation(proj, provider, model, status, profile=active_host_profile(),
                            operation_kind=operation_kind)
    decision = invocation.prepare()
    lease = status.get("lease") or {}
    troot = status.get("trust_root") or {}
    return _ok({
        "schema": "agenthub.mcp.authorize-check/1",
        "ok": True,
        "read_only": True,
        "authorized": status["authorized"],
        "orchestration": decision,
        "dispatch_ready": decision["status"] == "PREPARED",
        "auth_tier": status.get("auth_tier"),
        "auth_source": status.get("auth_source"),
        "reason_code": status["reason_code"],
        "blockers": status["blockers"],
        "project": str(proj),
        "provider": provider,
        "model": model,
        "operation_kind": operation_kind,
        "authority_snapshot": (authority_block(invocation.snapshot)
                              if invocation.snapshot else None),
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


def _unified_target(snapshot: dict, args: dict[str, Any]) -> dict[str, Any]:
    provider = str(args.get("provider") or "").strip()
    model = str(args.get("model") or "").strip()
    service_id = str(args.get("service_id") or "").strip() or None
    execution_class = str(args.get("execution_class") or "").strip().upper() or None
    if provider and provider != "auto":
        target = {"client_id": provider}
        if model and model != "auto":
            target["model_id"] = model
        if service_id:
            target["service_id"] = service_id
        if "model_id" not in target:
            try:
                row = execution_resources.select(
                    snapshot, client_id=provider, service_id=service_id,
                    execution_class=execution_class)
                target["model_id"] = row["model_id"]
            except ContractValidationError as exc:
                if exc.reason_code != "RESOURCE_NOT_FOUND":
                    raise
                # Runtime-only Manual/Local rows have no model binding.
                target["model_id"] = "UNKNOWN"
        return target
    row = execution_resources.select(
        snapshot, execution_class=execution_class, model_id=model if model != "auto" else None,
        service_id=service_id, allow_auto=True)
    return {"client_id": row["client_id"], "model_id": row["model_id"],
            "service_id": row["service_id"]}


def _authorize_unified(proj: Path, snapshot: dict, target: dict, args: dict[str, Any]) -> dict[str, Any]:
    provider = target["client_id"]
    test_only = active_host_profile().test_only(provider)
    expected = args.get("expected_artifacts") or []
    # A runtime-only Manual/Local declaration has no model binding.  Report its
    # class boundary instead of degrading into RESOURCE_NOT_FOUND.
    try:
        runtime_rows = execution_resources.discover(snapshot)["resources"]
    except ContractValidationError:
        runtime_rows = []
    for row in runtime_rows:
        if row.get("client_id") == provider and row.get("model_binding") == "UNBOUND" \
                and row.get("execution_class") in {"MANUAL_HANDOFF", "LOCAL"}:
            cls = row["execution_class"]
            return {
                "authorized": False,
                "status": "MANUAL_REQUIRED" if cls == "MANUAL_HANDOFF" else "BLOCKED",
                "reason_code": "MANUAL_ONLY" if cls == "MANUAL_HANDOFF" else "LOCAL_EXECUTION_REQUIRED",
                "blockers": ["MANUAL_ONLY" if cls == "MANUAL_HANDOFF" else "LOCAL_EXECUTION_REQUIRED"],
                "binding": None, "execution_class": cls, "test_only": test_only,
            }
    try:
        binding = execution_resources.resolve_execution_resource(
            snapshot, target, test_only=test_only, expected_artifacts=expected)
    except ContractValidationError as exc:
        return {
            "authorized": False,
            "status": "MANUAL_REQUIRED" if exc.reason_code == "MANUAL_ONLY" else "BLOCKED",
            "reason_code": exc.reason_code,
            "blockers": [exc.reason_code],
            "binding": None,
            "execution_class": str(args.get("execution_class") or "").upper() or None,
            "test_only": test_only,
        }
    cls = binding["execution_class"]
    claimed = str(args.get("execution_class") or "").strip().upper()
    if claimed and claimed != cls:
        return dict(authorized=False, status="BLOCKED", reason_code="EXECUTION_CLASS_MISMATCH",
                    blockers=["EXECUTION_CLASS_MISMATCH"], binding=binding,
                    execution_class=cls, test_only=test_only)
    if cls == "AGENT_RUNTIME":
        if test_only:
            from l01 import bridge
            doctor = bridge.doctor(proj, provider)
            if doctor.get("status") not in {"READY", "SUPPORTED_TEST_ONLY"}:
                return {
                    "authorized": False, "status": "BLOCKED",
                    "reason_code": doctor.get("reason_code") or "RESOURCE_NOT_READY",
                    "blockers": [doctor.get("reason_code") or "RESOURCE_NOT_READY"],
                    "binding": binding, "execution_class": cls, "test_only": True,
                    "doctor": doctor,
                }
        return {
            "authorized": True, "status": "AUTHORIZED", "reason_code": "OK",
            "blockers": [], "binding": binding, "execution_class": cls,
            "test_only": test_only,
        }
    if cls == "MODEL_ONLY":
        adapter = (binding.get("agent_runtime") or {}).get("adapter_config") or {}
        if adapter.get("enabled") is not True:
            return {
                "authorized": False, "status": "BLOCKED", "reason_code": "CLIENT_NOT_AVAILABLE",
                "blockers": ["CLIENT_NOT_AVAILABLE"], "binding": binding,
                "execution_class": cls, "test_only": test_only,
            }
        if test_only:
            ok = mcp_runtime.host_model_only_port(proj, binding) is not None
            if not ok:
                return {
                    "authorized": False, "status": "BLOCKED",
                    "reason_code": "RESOURCE_NOT_READY",
                    "blockers": ["MODEL_ONLY_PORT_UNAVAILABLE"], "binding": binding,
                    "execution_class": cls, "test_only": True,
                }
        else:
            boundary = binding.get("cost_boundary") or {}
            if boundary.get("required") is True and str(boundary.get("status")).upper() != "VERIFIED":
                return {
                    "authorized": False, "status": "BLOCKED",
                    "reason_code": "COST_BOUNDARY_UNKNOWN",
                    "blockers": ["COST_BOUNDARY_UNKNOWN"], "binding": binding,
                    "execution_class": cls, "test_only": False,
                }
        return {
            "authorized": True, "status": "AUTHORIZED", "reason_code": "OK",
            "blockers": [], "binding": binding, "execution_class": cls,
            "test_only": test_only,
        }
    return {
        "authorized": False,
        "status": "MANUAL_REQUIRED" if cls == "MANUAL_HANDOFF" else "BLOCKED",
        "reason_code": "MANUAL_ONLY" if cls == "MANUAL_HANDOFF" else "LOCAL_EXECUTION_REQUIRED",
        "blockers": ["MANUAL_ONLY" if cls == "MANUAL_HANDOFF" else "LOCAL_EXECUTION_REQUIRED"],
        "binding": binding, "execution_class": cls, "test_only": test_only,
    }


def _handle_ah_authorize_unified(args: dict[str, Any]) -> dict[str, Any]:
    proj = _resolve_project_dir(args.get("project"))
    snapshot = active_host_profile().bindings()
    try:
        target = _unified_target(snapshot, args)
    except ContractValidationError as exc:
        return _ok({
            "schema": "agenthub.mcp.authorize-check/1",
            "ok": True, "read_only": True, "authorized": False,
            "status": "BLOCKED", "reason_code": exc.reason_code,
            "blockers": [exc.reason_code], "project": str(proj),
            "provider": args.get("provider"), "model": args.get("model"),
            "model_requests": 0,
        })
    decision = _authorize_unified(proj, snapshot, target, args)
    binding = decision.get("binding") or {}
    authority = None
    if decision["authorized"]:
        invocation = Invocation(proj, target["client_id"], target["model_id"], decision,
                                service_id=binding["binding_key"], profile=active_host_profile(),
                                execution_class=decision["execution_class"],
                                outputs=args.get("expected_artifacts") or [])
        prepared = invocation.prepare()
        if invocation.snapshot:
            authority = authority_block(invocation.snapshot)
        if prepared["status"] != "PREPARED":
            decision.update(authorized=False, status="BLOCKED", reason_code=prepared["reason_code"],
                            blockers=[prepared["reason_code"]])
    return _ok({
        "authority_snapshot": authority,
        "schema": "agenthub.mcp.authorize-check/1",
        "ok": True,
        "read_only": True,
        "authorized": decision["authorized"],
        "dispatch_ready": decision["authorized"],
        "status": decision["status"],
        "reason_code": decision["reason_code"],
        "blockers": decision["blockers"],
        "project": str(proj),
        "provider": target["client_id"],
        "model": target["model_id"],
        "execution_class": decision.get("execution_class"),
        "resource": execution_resources.resource_public(binding) if binding else None,
        "orchestration": binding or None,
        "test_only": decision.get("test_only"),
        "doctor": decision.get("doctor"),
        "model_requests": 0,
    })


def _handle_ah_dispatch_unified(args: dict[str, Any], proj: Path,
                                *, delivery_tree: Path | None = None) -> dict[str, Any]:
    effort = args.get("effort")
    if effort is not None:
        effort = str(effort).strip()
    task_kind = str(args.get("task_kind") or "coding").strip().lower()
    if task_kind not in ("coding", "add_tests", "targeted_fix", "docs", "format",
                         "log_summary", "analysis"):
        raise ValueError(f"INVALID_TASK_KIND: {task_kind!r}")
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("PROMPT_REQUIRED: 'prompt' must be a non-empty string")
    raw_expected = args.get("expected_artifacts") or []
    if not isinstance(raw_expected, list):
        raise ValueError("expected_artifacts must be a list")
    raw_inputs = args.get("inputs") or []
    if not isinstance(raw_inputs, list):
        raise ValueError("inputs must be a list of project-relative strings")
    timeout = int(args.get("timeout", 180))
    if not 1 <= timeout <= 600:
        raise ValueError("timeout must be between 1 and 600 seconds")
    dry_run = args.get("dry_run", False)
    if type(dry_run) is not bool:
        raise ValueError("INVALID_DRY_RUN")
    output_schema = args.get("output_schema")
    if output_schema is not None and not isinstance(output_schema, dict):
        raise ValueError("output_schema must be an object")

    snapshot = active_host_profile().bindings()
    try:
        target = _unified_target(snapshot, args)
    except ContractValidationError as exc:
        return _ok({
            "schema": "agenthub.mcp.dispatch-task/1", "ok": False,
            "status": "BLOCKED", "task_kind": task_kind,
            "reason_code": exc.reason_code, "reason_detail": exc.detail,
            "model_requests": 0,
        })
    decision = _authorize_unified(proj, snapshot, target, args)
    binding = decision.get("binding")
    if not decision["authorized"]:
        return _ok({
            "schema": "agenthub.mcp.dispatch-task/1", "ok": False,
            "status": decision["status"], "task_kind": task_kind,
            "reason_code": decision["reason_code"],
            "reason_detail": "Fail-closed execution-resource authorization.",
            "blockers": decision["blockers"],
            "provider": target["client_id"], "model": target["model_id"],
            "execution_class": decision.get("execution_class"),
            "resource": execution_resources.resource_public(binding) if binding else None,
            "model_requests": 0,
        })
    execution_class = decision["execution_class"]
    expected_artifacts = _validate_relpath_list(raw_expected, "expected_artifacts")
    explicit_inputs = _validate_relpath_list(raw_inputs, "inputs")
    if execution_class == "MODEL_ONLY" and expected_artifacts:
        return _ok({
            "schema": "agenthub.mcp.dispatch-task/1", "ok": False,
            "status": "BLOCKED", "task_kind": task_kind,
            "reason_code": "MODEL_ONLY_FILE_EDIT_FORBIDDEN",
            "reason_detail": "model-only execution cannot promise project artifacts",
            "execution_class": execution_class, "model_requests": 0,
        })
    dispatch_prompt = prompt if execution_class == "MODEL_ONLY" else _build_dispatch_prompt(
        prompt, task_kind, expected_artifacts, None)
    invocation = Invocation(
        proj, target["client_id"], target["model_id"], decision, kind=task_kind,
        profile=active_host_profile(),
        prompt=dispatch_prompt, inputs=explicit_inputs, outputs=expected_artifacts,
        timeout=timeout, execution_class=execution_class,
        service_id=target.get("service_id"), output_schema=output_schema)
    prepared = invocation.prepare()
    if prepared["status"] != "PREPARED":
        return _ok({
            "schema": "agenthub.mcp.dispatch-task/1", "ok": False,
            "status": "BLOCKED" if prepared["status"] != "MANUAL_REQUIRED" else "MANUAL_REQUIRED",
            "task_kind": task_kind, "reason_code": prepared["reason_code"],
            "orchestration": prepared, "execution_class": execution_class,
            "model_requests": 0,
        })
    if dry_run:
        return _ok({
            "schema": "agenthub.mcp.dispatch-task/1", "ok": True,
            "status": "DRY_RUN", "orchestration": prepared, "task_kind": task_kind,
            "project": str(proj), "provider": target["client_id"],
            "model": target["model_id"], "execution_class": execution_class,
            "expected_artifacts": expected_artifacts, "inputs": explicit_inputs,
            "resource": execution_resources.resource_public(binding),
            "model_requests": 0,
        })

    sdir = _workflow_state_dir()
    record = dict(run_id=invocation.run_id, project=str(proj), created_at=utc_now(),
                  status="UNCERTAIN", reason_code="UNKNOWN_REQUIRES_RECONCILE")
    try:
        if sdir is None:
            raise OSError("missing data root")
        sdir.mkdir(parents=True, exist_ok=True)
        path = sdir / (invocation.run_id + ".json")
        atomic_write_json(path, record)
    except OSError:
        return _ok(dict(schema="agenthub.mcp.dispatch-task/1", ok=False,
                        status="BLOCKED", reason_code="STATE_UNAVAILABLE",
                        model_requests=0))
    try:
        run_res = invocation.execute(proj, effort, delivery_tree)
        if execution_class == "MODEL_ONLY":
            summary = {"artifact_count": len(run_res.get("artifacts") or []),
                       "artifact_paths": [a.get("path") for a in run_res.get("artifacts") or []
                                          if isinstance(a, dict)],
                       "diff_stat": ""}
        else:
            summary = _collect_change_summary(proj, expected_artifacts, run_res)
    except Exception:
        return _ok(dict(record, schema="agenthub.mcp.dispatch-task/1", ok=False,
                        model_requests=None, reconcile_required=True,
                        replay_allowed=False))
    out_payload = {
        "schema": "agenthub.mcp.dispatch-task/1",
        "ok": run_res.get("status") == "RESULT_READY",
        "status": run_res.get("status"),
        "orchestration": run_res["orchestration"],
        "reconcile_required": run_res["orchestration"]["reconcile_required"],
        "replay_allowed": run_res["orchestration"]["replay_allowed"],
        "task_kind": task_kind,
        "reason_code": run_res.get("reason_code"),
        "reason_detail": run_res.get("reason_detail"),
        "project": str(proj),
        "provider": target["client_id"],
        "requested_model": target["model_id"],
        "execution_class": execution_class,
        "attempt_id": run_res.get("attempt_id"),
        "run_id": run_res.get("run_id"),
        "artifact_paths": summary["artifact_paths"],
        "artifacts": run_res.get("artifacts"),
        "change_summary": summary,
        "resource": execution_resources.resource_public(binding),
        "structured_output": (run_res["orchestration"].get("data") or {}).get("structured_output")
        if execution_class == "MODEL_ONLY" else None,
        "model_requests": run_res["model_requests"],
        "usage_accounting": run_res.get("usage_accounting"),
        "authority_snapshot": run_res.get("authority_snapshot"),
    }
    record.update(status=out_payload["status"], result=out_payload, finished_at=utc_now(),
                  reason_code=out_payload["reason_code"])
    try:
        atomic_write_json(path, record)
    except (OSError, TypeError, ValueError):
        return _ok(dict(schema=out_payload["schema"], ok=False, run_id=invocation.run_id,
                        status="UNCERTAIN", reason_code="STATE_WRITE_FAILED",
                        reconcile_required=True, replay_allowed=False,
                        model_requests=out_payload.get("model_requests")))
    return _ok(out_payload)


def _handle_ah_review_git_diff(args: dict[str, Any]) -> dict[str, Any]:
    proj = _resolve_project_dir(args.get("project"))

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
    dep_summary_mode = str(args.get("dep_summary_mode") or git_context.DEFAULT_DEP_SUMMARY_MODE).strip().lower()
    force_refresh = bool(args.get("force_refresh", False))
    dry_run = bool(args.get("dry_run", False))
    risk = str(args.get("risk") or "low").strip().lower()
    base_ref = args.get("base_ref")
    if base_ref is not None:
        base_ref = str(base_ref)
    extra_inputs = args.get("extra_inputs")
    if extra_inputs is not None and not isinstance(extra_inputs, list):
        raise ValueError("extra_inputs must be a list of project-relative strings")
    focus = args.get("focus")
    if focus is not None:
        focus = str(focus)

    route = model_routing.resolve_provider_and_model(
        project=proj,
        provider=args.get("provider"),
        model=args.get("model"),
        role="review",
        risk=risk,
        goal=focus or "",
        files_touched=len(extra_inputs or []) or 1,
        needs_review=True,
        force_override=bool(args.get("force_override") or args.get("override_quota_gate")),
    )
    if route["blocked"]:
        return _ok({
            "schema": "agenthub.mcp.review-git-diff/1",
            "ok": False,
            "status": "BLOCKED",
            "reason_code": route["reason_code"],
            "reason_detail": route["reason_detail"],
            "model_router": route["model_router"],
            "model_requests": 0,
        })
    provider = route["provider"]
    client_key = route["client_key"]
    model = route["model"]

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
            "model_router": route["model_router"],
            "model_requests": 0,
        })

    ctx = git_context.collect_git_diff_context(
        proj,
        base_ref=base_ref,
        explicit_inputs=[str(x) for x in (extra_inputs or [])],
        include_deps=include_deps,
        max_files=max_files,
        max_total_bytes=max_total_bytes,
        dep_summary_mode=dep_summary_mode,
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

    prompt_text = _build_review_prompt(ctx, review_artifact, focus)
    fp_git = git_context.compute_diff_fingerprint(proj, ctx)
    prompt_hash = hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()
    fingerprint = {
        "repo_head_sha": fp_git["repo_head_sha"],
        "diff_hash": fp_git["diff_hash"],
        "provider": provider,
        "model": model,
        "prompt_hash": prompt_hash,
    }
    cache_key = hashlib.sha256(
        json.dumps(fingerprint, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    cache_dir = _review_cache_dir()
    cached = None if force_refresh else _load_cached_review(cache_dir, cache_key, fingerprint)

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
            "fingerprint": fingerprint,
            "cache_key": cache_key,
            "cache_hit_available": cached is not None,
            "git_context": ctx,
            "daily_budget": auth.get("daily_budget"),
            "budget": auth["budget"],
            "model_router": route["model_router"],
            "model_requests": 0,
        })

    if cached is not None:
        report_content = str(cached["report_content"])
        artifact_meta = _write_safe_project_text(proj, review_artifact, report_content)
        return _ok({
            "schema": "agenthub.mcp.review-git-diff/1",
            "ok": True,
            "status": "RESULT_READY",
            "cache_hit": True,
            "force_refresh": force_refresh,
            "cache_key": cache_key,
            "fingerprint": fingerprint,
            "auth_tier": auth.get("auth_tier"),
            "auth_source": auth.get("auth_source"),
            "reason_code": "CACHE_HIT",
            "reason_detail": "0-Token review cache hit for unchanged repo/diff/model/prompt fingerprint.",
            "detail": "0-Token review cache hit.",
            "stderr_tail": "",
            "project": str(proj),
            "provider": provider,
            "requested_model": model,
            "reported_model": cached.get("reported_model") or model,
            "model_match": True,
            "attempt_id": None,
            "run_id": None,
            "review_artifact": review_artifact,
            "artifacts": [artifact_meta],
            "summary": _summarize_report(report_content),
            "daily_budget": auth.get("daily_budget"),
            "budget_after": auth["budget"],
            "git_context": ctx,
            "model_router": route["model_router"],
            "model_requests": 0,
        })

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
    if ok:
        _save_cached_review(
            cache_dir,
            cache_key,
            fingerprint,
            proj=proj,
            review_artifact=review_artifact,
            reported_model=str(run_res.get("reported_model") or model),
        )
    from agenthub_orchestration.usage import build_usage_accounting, process_launch_count, provider_request_count
    accounting = run_res.get("usage_accounting") or build_usage_accounting(
        receipt=run_res, test_only=False, adapter_kind=client_key,
        settlement=run_res.get("quota_settlement"))
    return _ok({
        "schema": "agenthub.mcp.review-git-diff/1",
        "ok": ok,
        "status": run_res.get("status"),
        "cache_hit": False,
        "force_refresh": force_refresh,
        "cache_key": cache_key,
        "fingerprint": fingerprint,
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
        "model_router": route["model_router"],
        "model_requests": provider_request_count(accounting),
        "process_launches": process_launch_count(accounting),
        "usage_accounting": accounting,
    })


def _filter_report_by_severity(content: str, severity_filter: str) -> tuple[str, dict[str, Any]]:
    mode = str(severity_filter or "all").strip().lower()
    if mode == "all":
        return content, {
            "original_chars": len(content),
            "filtered_chars": len(content),
            "saved_chars": 0,
        }

    allowed = {
        "high": {"high"},
        "high_medium": {"high", "medium"},
        "medium": {"medium"},
        "low": {"low"},
    }.get(mode)
    if allowed is None:
        raise ValueError(f"INVALID_SEVERITY_FILTER: {severity_filter!r}")

    def _norm_sev(token: str) -> str:
        t = token.strip().lower()
        return "high" if t == "critical" else t

    title_lines: list[str] = []
    out_lines: list[str] = []
    section_sev: str | None = None
    pending_heading: str | None = None
    heading_emitted = False
    keep_continuation = False

    for raw in content.splitlines():
        s = raw.strip()
        if s.startswith("# ") and not s.startswith("## "):
            if not title_lines:
                title_lines.append(raw)
            continue

        if s.startswith("##"):
            m_head = re.search(r"(?i)\b(critical|high|medium|low)\b", s)
            section_sev = _norm_sev(m_head.group(1)) if m_head else "other"
            pending_heading = raw
            heading_emitted = False
            keep_continuation = section_sev in allowed
            continue

        is_item = bool(re.match(r"^\s*(?:\d+\.|[-*])\s+", raw))
        if is_item:
            m_item = re.search(r"(?i)\b(critical|high|medium|low)\b", s)
            item_sev = _norm_sev(m_item.group(1)) if m_item else section_sev
            if item_sev in allowed:
                if pending_heading and not heading_emitted:
                    if out_lines:
                        out_lines.append("")
                    out_lines.append(pending_heading)
                    heading_emitted = True
                out_lines.append(raw)
                keep_continuation = True
            else:
                keep_continuation = False
            continue

        if not s:
            if keep_continuation and out_lines and out_lines[-1] != "":
                out_lines.append("")
            continue

        if keep_continuation:
            if pending_heading and not heading_emitted and section_sev in allowed:
                if out_lines:
                    out_lines.append("")
                out_lines.append(pending_heading)
                heading_emitted = True
            out_lines.append(raw)

    body = "\n".join(out_lines).strip()
    if body:
        filtered = ("\n".join(title_lines) + "\n\n" + body).strip() if title_lines else body
    else:
        prefix = ("\n".join(title_lines) + "\n\n") if title_lines else ""
        filtered = f"{prefix}No findings matching severity_filter={mode}."

    return filtered, {
        "original_chars": len(content),
        "filtered_chars": len(filtered),
        "saved_chars": max(0, len(content) - len(filtered)),
    }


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
    severity_filter = str(args.get("severity_filter") or "all").strip().lower()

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
    filtered_text, filter_stats = _filter_report_by_severity(text, severity_filter)
    truncated = len(filtered_text) > max_chars
    shown = filtered_text[:max_chars] if truncated else filtered_text
    return _ok({
        "schema": "agenthub.mcp.read-review-report/1",
        "ok": True,
        "read_only": True,
        "project": str(proj),
        "report_path": rel,
        "sha256": sha256_file(resolved),
        "bytes": size,
        "severity_filter": severity_filter,
        "filter_stats": filter_stats,
        "truncated": truncated,
        "content": shown,
        "summary": _summarize_report(text),
        "model_requests": 0,
    })


def _resolve_data_root_safe() -> Path | None:
    try:
        return host_trust._resolve_data_root()
    except Exception:
        return None


def _review_cache_dir() -> Path | None:
    dr = _resolve_data_root_safe()
    if dr is None:
        return None
    return dr / "cache" / "review_diff_cache"


def _load_cached_review(
    cache_dir: Path | None,
    cache_key: str,
    fingerprint: dict[str, Any],
) -> dict[str, Any] | None:
    if cache_dir is None:
        return None
    entry_path = cache_dir / f"{cache_key}.json"
    data = read_json(entry_path, default=None)
    if not isinstance(data, dict) or data.get("schema") != "agenthub.mcp.review-cache/1":
        return None
    if data.get("fingerprint") != fingerprint:
        return None
    content = data.get("report_content")
    expected_sha = str(data.get("report_sha256") or "").lower()
    if not isinstance(content, str) or not expected_sha:
        return None
    actual_sha = hashlib.sha256(content.encode("utf-8")).hexdigest().lower()
    if actual_sha != expected_sha:
        return None
    return data


def _write_safe_project_text(proj: Path, rel: str, content: str) -> dict[str, Any]:
    target = proj / rel
    fs_security.assert_no_links_in_chain(proj, target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return {
        "path": rel,
        "sha256": sha256_file(target),
        "bytes": target.stat().st_size,
    }


def _save_cached_review(
    cache_dir: Path | None,
    cache_key: str,
    fingerprint: dict[str, Any],
    *,
    proj: Path,
    review_artifact: str,
    reported_model: str,
) -> None:
    if cache_dir is None:
        return
    try:
        resolved = _no_link_components(proj / review_artifact, proj)
        if not _regular_file(resolved) or resolved.stat().st_size > MAX_ARTIFACT_BYTES:
            return
        content = resolved.read_text(encoding="utf-8", errors="replace")
        report_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        cache_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(
            cache_dir / f"{cache_key}.json",
            {
                "schema": "agenthub.mcp.review-cache/1",
                "cache_key": cache_key,
                "fingerprint": fingerprint,
                "review_artifact": review_artifact,
                "reported_model": reported_model,
                "report_sha256": report_sha,
                "report_content": content,
                "created_at": utc_now(),
            },
        )
    except Exception:
        pass


def _normalize_exe_name(token: str) -> str:
    base = Path(token.strip()).name.lower()
    for ext in (".exe", ".cmd", ".bat"):
        if base.endswith(ext):
            base = base[: -len(ext)]
            break
    return base


def _has_traversal_part(text: str) -> bool:
    norm = text.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    return ".." in parts


def _looks_like_external_abs_path(val: str, proj: Path) -> bool:
    s = val.strip()
    if not s:
        return False
    is_win_abs = bool(re.match(r"^[A-Za-z]:[/\\]", s)) or s.startswith("\\\\")
    is_posix_abs = s.startswith("/") and (os.name != "nt" or "/" in s[1:] or len(s) > 3)
    if not (is_win_abs or is_posix_abs):
        return False
    try:
        resolved = Path(s).expanduser().resolve()
        return not resolved.is_relative_to(proj.resolve())
    except Exception:
        return True


def _load_project_allowed_commands(proj: Path) -> set[str]:
    policy_file = proj / ".agenthub_personal" / "local_check_policy.json"
    if not policy_file.is_file():
        return set()
    data = read_json(policy_file, default={})
    if not isinstance(data, dict):
        return set()
    out: set[str] = set()
    for item in data.get("allowed_commands") or []:
        if isinstance(item, str) and re.fullmatch(r"[A-Za-z0-9._+-]{1,64}", item.strip()):
            norm = _normalize_exe_name(item)
            if norm not in _HARD_DENIED_COMMANDS:
                out.add(norm)
    return out


def _resolve_project_venv_dir(proj: Path) -> Path | None:
    bin_dir = proj / ".venv" / ("Scripts" if os.name == "nt" else "bin")
    try:
        resolved = _no_link_components(bin_dir, proj)
    except Exception:
        return None
    return resolved if resolved.is_dir() else None


def _resolve_project_venv_exe(proj: Path, exe_name: str) -> Path | None:
    venv_dir = _resolve_project_venv_dir(proj)
    if venv_dir is None:
        return None
    if os.name == "nt":
        names = ["python.exe"] if exe_name in ("python", "python3", "py") else [f"{exe_name}.exe", exe_name]
    else:
        names = ["python3", "python"] if exe_name in ("python", "python3", "py") else [exe_name]
    for name in names:
        cand = venv_dir / name
        try:
            resolved = _no_link_components(cand, proj)
        except Exception:
            continue
        if _regular_file(resolved):
            return resolved
    return None


def _validate_local_check_command(
    raw_command: Any,
    proj: Path,
    work_dir: Path,
    *,
    extra_allowed: list[str] | None = None,
) -> tuple[list[str] | None, str | None, str | None]:
    if isinstance(raw_command, str):
        cmd_str = raw_command.strip()
        if not cmd_str:
            return None, "COMMAND_REQUIRED", "command must not be empty"
        if _SHELL_META_RE.search(cmd_str):
            return None, "DANGEROUS_COMMAND_BLOCKED", "Shell metacharacters and command chaining are blocked."
        if trust_policy._has_dangerous_command(cmd_str):
            return None, "DANGEROUS_COMMAND_BLOCKED", "Dangerous command pattern blocked."
        try:
            tokens = shlex.split(cmd_str, posix=(os.name != "nt"))
        except ValueError as exc:
            return None, "INVALID_COMMAND_SYNTAX", str(exc)
        if os.name == "nt":
            tokens = [
                t[1:-1] if len(t) >= 2 and ((t[0] == '"' and t[-1] == '"') or (t[0] == "'" and t[-1] == "'")) else t
                for t in tokens
            ]
    elif isinstance(raw_command, list) and raw_command and all(isinstance(x, str) for x in raw_command):
        tokens = [x for x in raw_command if x != ""]
        if not tokens:
            return None, "COMMAND_REQUIRED", "command list must not be empty"
        for tok in tokens:
            if _SHELL_META_RE.search(tok):
                return None, "DANGEROUS_COMMAND_BLOCKED", "Shell metacharacters are blocked in command arguments."
        if trust_policy._has_dangerous_command(" ".join(tokens)):
            return None, "DANGEROUS_COMMAND_BLOCKED", "Dangerous command pattern blocked."
    else:
        return None, "INVALID_COMMAND", "command must be a non-empty string or array of strings"

    exe_raw = tokens[0]
    if _has_traversal_part(exe_raw):
        return None, "PATH_TRAVERSAL_REFUSED", f"Executable path traversal refused: {exe_raw!r}"
    if "/" in exe_raw or "\\" in exe_raw:
        return None, "COMMAND_NOT_ALLOWLISTED", "Bare allowlisted executable name required (no directory separators)."

    exe_name = _normalize_exe_name(exe_raw)
    if exe_name in _HARD_DENIED_COMMANDS:
        return None, "DANGEROUS_COMMAND_BLOCKED", f"Command {exe_name!r} is hard-denied."

    allowed = set(_BUILTIN_LOCAL_CHECK_COMMANDS) | _load_project_allowed_commands(proj)
    for item in extra_allowed or []:
        if isinstance(item, str) and re.fullmatch(r"[A-Za-z0-9._+-]{1,64}", item.strip()):
            norm = _normalize_exe_name(item)
            if norm not in _HARD_DENIED_COMMANDS:
                allowed.add(norm)
    if exe_name not in allowed:
        return None, "COMMAND_NOT_ALLOWLISTED", f"Command {exe_name!r} is not in the local check allowlist."

    # Validate arguments for traversal, sensitive files, and interpreter inline-exec bypasses
    args_list = tokens[1:]
    for arg in args_list:
        check_vals = [arg]
        if "=" in arg and arg.startswith("-"):
            check_vals.append(arg.split("=", 1)[1])
        for val in check_vals:
            if _has_traversal_part(val):
                return None, "PATH_TRAVERSAL_REFUSED", f"Path traversal refused in argument: {arg!r}"
            if _sensitive(val):
                return None, "SENSITIVE_PATH_REFUSED", f"Sensitive path refused in argument: {arg!r}"
            if _looks_like_external_abs_path(val, proj):
                return None, "PATH_TRAVERSAL_REFUSED", f"External absolute path refused: {arg!r}"

    if exe_name in ("python", "python3", "py"):
        if any(a in ("-c", "-e", "--command") or a.startswith("-c") for a in args_list):
            return None, "DANGEROUS_COMMAND_BLOCKED", "Inline python execution (-c) is blocked; use -m <module> or a project script."
        if "-m" in args_list:
            m_idx = args_list.index("-m")
            if m_idx + 1 >= len(args_list):
                return None, "INVALID_COMMAND", "python -m requires a module name."
            mod_name = args_list[m_idx + 1].split(".", 1)[0]
            if mod_name not in _SAFE_PYTHON_MODULES:
                return None, "COMMAND_NOT_ALLOWLISTED", f"Python module {args_list[m_idx + 1]!r} is not allowlisted."
            if mod_name == "pip" and (m_idx + 2 >= len(args_list) or args_list[m_idx + 2] != "check"):
                return None, "COMMAND_NOT_ALLOWLISTED", "Only 'pip check' is allowlisted for pip."
        else:
            py_scripts = [a for a in args_list if not a.startswith("-") and a.lower().endswith(".py")]
            if not py_scripts:
                return None, "COMMAND_NOT_ALLOWLISTED", "Python check requires -m <allowlisted_module> or a project .py script."
            for sp in py_scripts:
                try:
                    resolved = _no_link_components(work_dir / sp, proj)
                    if not _regular_file(resolved):
                        return None, "SCRIPT_NOT_FOUND", f"Script not found inside project: {sp!r}"
                except Exception:
                    return None, "PATH_TRAVERSAL_REFUSED", f"Script escapes project root: {sp!r}"
        venv_py = _resolve_project_venv_exe(proj, exe_name)
        resolved_exe = str(venv_py) if venv_py is not None else sys.executable
        return [resolved_exe, *args_list], None, None

    if exe_name == "node":
        if any(a in ("-e", "--eval", "-p", "--print") for a in args_list):
            return None, "DANGEROUS_COMMAND_BLOCKED", "Inline node evaluation (-e/-p) is blocked."
    elif exe_name == "git":
        sub = next((a for a in args_list if not a.startswith("-")), "")
        if sub not in _SAFE_GIT_SUBCOMMANDS:
            return None, "DANGEROUS_COMMAND_BLOCKED", f"Only read-only git subcommands are allowed (got {sub!r})."
    elif exe_name in ("npm", "pnpm", "yarn"):
        sub = next((a for a in args_list if not a.startswith("-")), "")
        if sub in ("publish", "login", "adduser", "exec", "dlx"):
            return None, "DANGEROUS_COMMAND_BLOCKED", f"Subcommand {sub!r} is blocked for {exe_name}."
    elif exe_name == "cmake" and "-P" in args_list:
        return None, "DANGEROUS_COMMAND_BLOCKED", "cmake -P script mode is blocked."

    venv_tool = _resolve_project_venv_exe(proj, exe_name)
    resolved_cmd_exe = str(venv_tool) if venv_tool is not None else exe_raw
    return [resolved_cmd_exe, *args_list], None, None


def _summarize_check_output(raw_text: str, exit_code: int, max_chars: int) -> tuple[str, list[str], bool]:
    lines = [ln.rstrip() for ln in raw_text.splitlines()]
    failed_cases: list[str] = []
    seen_cases: set[str] = set()
    for ln in lines:
        s = ln.strip()
        if (
            s.startswith("FAILED ")
            or re.match(r"^(?:FAIL|ERROR):\s+", s)
            or "***Failed" in s
            or re.match(r"^\d+/\d+\s+Test\s+#\d+:.*\*\*\*Failed", s)
        ):
            if s not in seen_cases:
                seen_cases.add(s)
                failed_cases.append(s)
                if len(failed_cases) >= 30:
                    break

    if exit_code == 0:
        kept = [
            ln for ln in lines[-25:]
            if ln.strip()
        ]
        summary = "\n".join(kept) if kept else "Command completed with exit code 0."
    else:
        error_lines: list[str] = []
        seen_err: set[str] = set()
        err_pat = re.compile(
            r"(?i)(?:^FAILED\s+|^(?:FAIL|ERROR):\s+|\*\*\*Failed|AssertionError|Traceback|"
            r"\berror(?:\s+C\d+)?:\s*|fatal error:|CMake Error|^E\s{2,})"
        )
        for ln in lines:
            if err_pat.search(ln.strip()):
                if ln not in seen_err:
                    seen_err.add(ln)
                    error_lines.append(ln)
        tail_lines = [ln for ln in lines[-20:] if ln.strip() and ln not in seen_err]
        combined = error_lines + (["--- tail ---"] + tail_lines if tail_lines else [])
        summary = "\n".join(combined) if combined else "\n".join(lines[-30:])

    truncated = len(summary) > max_chars or len(raw_text) > len(summary)
    if len(summary) > max_chars:
        suffix = "\n... [truncated]"
        summary = summary[: max(0, max_chars - len(suffix))].rstrip() + suffix
    return summary, failed_cases, truncated


def _execute_local_check_core(
    raw_project: Any,
    command: Any,
    *,
    subdir: Any = None,
    allowed_commands: Any = None,
    timeout: int = 120,
    max_chars: int = 4000,
) -> dict[str, Any]:
    if not isinstance(raw_project, str) or not raw_project.strip():
        raise ValueError("PROJECT_REQUIRED: 'project' must be a non-empty directory path")
    if _has_traversal_part(raw_project):
        return {
            "schema": "agenthub.mcp.local-check/1",
            "ok": False,
            "status": "BLOCKED",
            "reason_code": "PATH_TRAVERSAL_REFUSED",
            "reason_detail": "Project path contains '..' traversal.",
            "model_requests": 0,
        }

    _, escape_code = trust_policy.match_trust_root(raw_project)
    if escape_code:
        return {
            "schema": "agenthub.mcp.local-check/1",
            "ok": False,
            "status": "BLOCKED",
            "reason_code": escape_code,
            "reason_detail": f"Project path blocked by trust-root escape check ({escape_code}).",
            "model_requests": 0,
        }

    proj = _resolve_project_dir(raw_project)
    _no_link_components(proj, proj)

    work_dir = proj
    if subdir is not None and str(subdir).strip():
        rel_sub = _safe_relpath(subdir)
        if not rel_sub:
            return {
                "schema": "agenthub.mcp.local-check/1",
                "ok": False,
                "status": "BLOCKED",
                "reason_code": "PATH_TRAVERSAL_REFUSED",
                "reason_detail": f"Invalid subdir: {subdir!r}",
                "model_requests": 0,
            }
        try:
            resolved_sub = _no_link_components(proj / rel_sub, proj)
        except Exception:
            return {
                "schema": "agenthub.mcp.local-check/1",
                "ok": False,
                "status": "BLOCKED",
                "reason_code": "PATH_TRAVERSAL_REFUSED",
                "reason_detail": f"Subdir escapes project root or contains links: {subdir!r}",
                "model_requests": 0,
            }
        if not resolved_sub.is_dir():
            raise FileNotFoundError(f"SUBDIR_NOT_FOUND: {rel_sub}")
        work_dir = resolved_sub

    timeout_val = int(timeout)
    if not 1 <= timeout_val <= 600:
        raise ValueError("timeout must be between 1 and 600 seconds")
    max_chars_val = int(max_chars)
    if not 256 <= max_chars_val <= 32000:
        raise ValueError("max_chars must be between 256 and 32000")

    if allowed_commands is not None and not isinstance(allowed_commands, list):
        raise ValueError("allowed_commands must be a list of command names")

    argv, block_code, block_detail = _validate_local_check_command(
        command,
        proj,
        work_dir,
        extra_allowed=[str(x) for x in (allowed_commands or [])],
    )
    if block_code or not argv:
        return {
            "schema": "agenthub.mcp.local-check/1",
            "ok": False,
            "status": "BLOCKED",
            "reason_code": block_code or "COMMAND_BLOCKED",
            "reason_detail": block_detail or "Local check command blocked.",
            "project": str(proj),
            "cwd": str(work_dir),
            "model_requests": 0,
        }

    run_env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
    venv_dir = _resolve_project_venv_dir(proj)
    if venv_dir is not None:
        cur_path = run_env.get("PATH") or ""
        run_env["PATH"] = f"{venv_dir}{os.pathsep}{cur_path}" if cur_path else str(venv_dir)
    started = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            cwd=str(work_dir),
            env=run_env,
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_val,
        )
    except subprocess.TimeoutExpired as exc:
        duration_ms = int((time.monotonic() - started) * 1000)
        partial = ((exc.stdout or "") + ("\n" + exc.stderr if exc.stderr else "")).strip()
        summary, failed_cases, truncated = _summarize_check_output(partial, 124, max_chars_val)
        return {
            "schema": "agenthub.mcp.local-check/1",
            "ok": False,
            "status": "TIMEOUT",
            "reason_code": "LOCAL_CHECK_TIMEOUT",
            "exit_code": 124,
            "command": argv,
            "project": str(proj),
            "cwd": str(work_dir),
            "failed_cases": failed_cases,
            "summary": summary,
            "truncated": truncated,
            "raw_output_chars": len(partial),
            "duration_ms": duration_ms,
            "model_requests": 0,
        }
    except FileNotFoundError:
        return {
            "schema": "agenthub.mcp.local-check/1",
            "ok": False,
            "status": "FAILED",
            "reason_code": "COMMAND_NOT_FOUND",
            "reason_detail": f"Executable not found on PATH: {argv[0]!r}",
            "exit_code": 127,
            "command": argv,
            "project": str(proj),
            "cwd": str(work_dir),
            "failed_cases": [],
            "summary": f"Executable not found: {argv[0]}",
            "truncated": False,
            "raw_output_chars": 0,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "model_requests": 0,
        }

    duration_ms = int((time.monotonic() - started) * 1000)
    combined = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
    summary, failed_cases, truncated = _summarize_check_output(combined, proc.returncode, max_chars_val)
    return {
        "schema": "agenthub.mcp.local-check/1",
        "ok": proc.returncode == 0,
        "status": "PASSED" if proc.returncode == 0 else "FAILED",
        "exit_code": proc.returncode,
        "command": argv,
        "project": str(proj),
        "cwd": str(work_dir),
        "failed_cases": failed_cases,
        "summary": summary,
        "truncated": truncated,
        "raw_output_chars": len(combined),
        "duration_ms": duration_ms,
        "model_requests": 0,
    }


def _format_precheck_prompt_injection(precheck: dict[str, Any]) -> str:
    failed = ", ".join(precheck.get("failed_cases") or []) or "(see summary)"
    summary = str(precheck.get("summary") or "").strip()[:2500]
    return "\n".join([
        "0-Token Precheck Failure Summary (focus strictly on these failures; Do NOT scan unrelated files across the repository):",
        f"Exit code: {precheck.get('exit_code')}",
        f"Failed cases: {failed}",
        summary,
    ])


def _handle_ah_run_local_check(args: dict[str, Any]) -> dict[str, Any]:
    return _ok(_execute_local_check_core(
        args.get("project"),
        args.get("command"),
        subdir=args.get("subdir"),
        allowed_commands=args.get("allowed_commands"),
        timeout=int(args.get("timeout", 120)),
        max_chars=int(args.get("max_chars", 4000)),
    ))


def _validate_relpath_list(raw_list: Any, label: str) -> list[str]:
    if not isinstance(raw_list, list):
        raise ValueError(f"{label} must be a list of project-relative strings")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_list:
        rel = _safe_relpath(item)
        if not rel or _sensitive(rel):
            raise ValueError(f"INVALID_{label.upper()}: {item!r}")
        if rel not in seen:
            seen.add(rel)
            out.append(rel)
    return out


def _build_dispatch_prompt(
    prompt: str,
    task_kind: str,
    expected_artifacts: list[str],
    ctx: dict[str, Any] | None,
) -> str:
    kind_hint = {
        "coding": "Implement the requested changes cleanly and preserve existing contracts.",
        "add_tests": "Author or extend focused unit tests covering normal and edge cases.",
        "targeted_fix": "Apply a minimal, surgical fix to resolve the targeted issue without unrelated edits.",
    }.get(task_kind, "")
    lines = [
        HEADLESS_TOOL_GUARDRAIL,
        "",
        f"Task kind: {task_kind}. {kind_hint}".strip(),
        "",
        prompt.strip(),
        "",
        f"Expected output artifact(s): {', '.join(expected_artifacts)}",
    ]
    if ctx:
        dep_summary_block = git_context.format_dependency_summaries(ctx)
        if dep_summary_block:
            lines.extend(["", dep_summary_block])
    return "\n".join(lines)


def _post_run_quota_status(proj: Path, provider: str, auth: dict[str, Any], run_res: dict[str, Any]) -> dict[str, Any]:
    daily_budget = auth.get("daily_budget")
    troot = auth.get("trust_root") or {}
    if auth.get("auth_source") == "trust_root" and troot.get("root_id"):
        limit = int(troot.get("daily_auto_limit") or trust_policy.DEFAULT_DAILY_AUTO_LIMIT)
        daily_budget = trust_policy.inspect_daily_budget(str(troot["root_id"]), limit)
    return {
        "auth_source": auth.get("auth_source"),
        "daily_budget": daily_budget,
        "launch_budget": run_res.get("budget_after") or auth.get("budget"),
        "quota_settlement": run_res.get("quota_settlement"),
    }


def _collect_change_summary(proj: Path, expected_artifacts: list[str], run_res: dict[str, Any]) -> dict[str, Any]:
    artifacts = list(run_res.get("artifacts") or [])
    artifact_paths = [str(a.get("path")) for a in artifacts if isinstance(a, dict) and a.get("path")]
    if not artifact_paths:
        artifact_paths = list(expected_artifacts)
    diff_stat = ""
    if (proj / ".git").exists() and artifact_paths:
        p = git_context._run_git(proj, ["diff", "--stat", "--", *artifact_paths])
        if p.returncode == 0:
            diff_stat = (p.stdout or "").strip()[:1500]
    return {
        "artifact_count": len(artifacts),
        "artifact_paths": artifact_paths,
        "diff_stat": diff_stat,
    }


def _handle_ah_dispatch_task(args: dict[str, Any], *, delivery_tree: Path | None = None) -> dict[str, Any]:
    proj = _resolve_project_dir(args.get("project"))
    effort = args.get("effort")
    if effort is not None:
        effort = str(effort).strip()
    task_kind = str(args.get("task_kind") or "coding").strip().lower()
    if task_kind not in ("coding", "add_tests", "targeted_fix", "docs", "format",
                         "log_summary", "analysis"):
        raise ValueError(f"INVALID_TASK_KIND: {task_kind!r}")
    risk = str(args.get("risk") or "low").strip().lower()

    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("PROMPT_REQUIRED: 'prompt' must be a non-empty string")
    provider_arg = str(args.get("provider") or "").strip()
    if args.get("execution_class") or provider_arg not in (
            "", "auto", "antigravity-cli", "codex"):
        return _handle_ah_dispatch_unified(args, proj, delivery_tree=delivery_tree)
    raw_expected = args.get("expected_artifacts")
    if not isinstance(raw_expected, list) or not raw_expected:
        raise ValueError("EXPECTED_ARTIFACTS_REQUIRED: 'expected_artifacts' must be a non-empty list")
    raw_inputs = args.get("inputs")
    if raw_inputs is not None and not isinstance(raw_inputs, list):
        raise ValueError("inputs must be a list of project-relative strings")

    timeout = int(args.get("timeout", 180))
    if not 1 <= timeout <= 600:
        raise ValueError("timeout must be between 1 and 600 seconds")
    from_git_diff = bool(args.get("from_git_diff", True))
    include_deps = bool(args.get("include_deps", True))
    dep_summary_mode = str(args.get("dep_summary_mode") or git_context.DEFAULT_DEP_SUMMARY_MODE).strip().lower()
    max_files = int(args.get("max_files", git_context.DEFAULT_MAX_FILES))
    max_total_bytes = int(args.get("max_total_bytes", git_context.DEFAULT_MAX_TOTAL_BYTES))
    dry_run = args.get("dry_run", False)
    if type(dry_run) is not bool:
        raise ValueError("INVALID_DRY_RUN")
    base_ref = args.get("base_ref")
    if base_ref is not None:
        base_ref = str(base_ref)

    route = model_routing.resolve_provider_and_model(
        project=proj,
        provider=args.get("provider"),
        model=args.get("model"),
        role=task_kind,
        risk=risk,
        goal=prompt,
        files_touched=len(raw_expected),
        force_override=bool(args.get("force_override") or args.get("override_quota_gate")),
    )
    if route["blocked"]:
        return _ok({
            "schema": "agenthub.mcp.dispatch-task/1",
            "ok": False,
            "status": "BLOCKED",
            "task_kind": task_kind,
            "reason_code": route["reason_code"],
            "reason_detail": route["reason_detail"],
            "model_router": route["model_router"],
            "model_requests": 0,
        })
    provider = route["provider"]
    client_key = route["client_key"]
    model = route["model"]

    auth = provider_cli.inspect_project_authorization(
        proj,
        provider,
        client_key,
        model,
        operation_kind="coding",
        inputs=[str(x) for x in (raw_inputs or [])],
        expected_artifacts=[str(x) for x in raw_expected],
    )
    if auth["authorized"] is not True:
        return _ok({
            "schema": "agenthub.mcp.dispatch-task/1",
            "ok": False,
            "status": "BLOCKED",
            "task_kind": task_kind,
            "orchestration": Invocation(proj, provider, model, auth, profile=active_host_profile()).prepare(),
            "auth_tier": auth.get("auth_tier"),
            "auth_source": auth.get("auth_source"),
            "reason_code": auth["reason_code"],
            "reason_detail": (
                "Fail-closed: Tier 1 trust-root allowance or active owner lease is required."
            ),
            "blockers": auth["blockers"],
            "owner_action_command": auth["owner_action_command"],
            "quota_status": {
                "auth_source": auth.get("auth_source"),
                "daily_budget": auth.get("daily_budget"),
                "launch_budget": auth.get("budget"),
            },
            "model_router": route["model_router"],
            "model_requests": 0,
        })

    expected_artifacts = _validate_relpath_list(raw_expected, "expected_artifacts")
    explicit_inputs = _validate_relpath_list(raw_inputs or [], "inputs")

    precheck_cmd = args.get("precheck_command")
    precheck: dict[str, Any] | None = None
    if precheck_cmd is not None and (not isinstance(precheck_cmd, str) or precheck_cmd.strip()):
        if dry_run:
            _, b_code, b_detail = _validate_local_check_command(precheck_cmd, proj, proj)
            if b_code:
                return _ok({
                    "schema": "agenthub.mcp.dispatch-task/1",
                    "ok": False,
                    "status": "BLOCKED",
                    "task_kind": task_kind,
                    "reason_code": b_code,
                    "reason_detail": b_detail,
                    "model_router": route["model_router"],
                    "model_requests": 0,
                })
        else:
            precheck = _execute_local_check_core(
                str(proj),
                precheck_cmd,
                subdir=args.get("precheck_subdir"),
                timeout=int(args.get("precheck_timeout", 120)),
                max_chars=int(args.get("precheck_max_chars", 3000)),
            )
            if precheck["status"] == "BLOCKED":
                return _ok({
                    "schema": "agenthub.mcp.dispatch-task/1",
                    "ok": False,
                    "status": "BLOCKED",
                    "task_kind": task_kind,
                    "reason_code": precheck.get("reason_code"),
                    "reason_detail": precheck.get("reason_detail"),
                    "precheck": precheck,
                    "model_router": route["model_router"],
                    "model_requests": 0,
                })
            if precheck.get("ok") and task_kind in model_routing.PURE_FIX_ROLES:
                return _ok({
                    "schema": "agenthub.mcp.dispatch-task/1",
                    "ok": True,
                    "status": "SHORT_CIRCUITED",
                    "task_kind": task_kind,
                    "auth_tier": auth.get("auth_tier"),
                    "auth_source": auth.get("auth_source"),
                    "reason_code": "PRECHECK_ALREADY_GREEN",
                    "reason_detail": "0-Token precheck passed for pure fix task; skipped model dispatch.",
                    "project": str(proj),
                    "provider": provider,
                    "model": model,
                    "artifact_paths": [],
                    "precheck": precheck,
                    "quota_status": {
                        "auth_source": auth.get("auth_source"),
                        "daily_budget": auth.get("daily_budget"),
                        "launch_budget": auth.get("budget"),
                    },
                    "model_router": route["model_router"],
                    "model_requests": 0,
                })

    ctx: dict[str, Any] | None = None
    if from_git_diff:
        try:
            ctx = git_context.collect_git_diff_context(
                proj,
                base_ref=base_ref,
                explicit_inputs=explicit_inputs,
                include_deps=include_deps,
                max_files=max_files,
                max_total_bytes=max_total_bytes,
                dep_summary_mode=dep_summary_mode,
            )
            input_relpaths = list(ctx["inputs"])
        except ValueError as exc:
            if "GIT_REPO_REQUIRED" in str(exc) and explicit_inputs:
                input_relpaths = explicit_inputs
            else:
                raise
    else:
        input_relpaths = explicit_inputs

    dispatch_prompt = _build_dispatch_prompt(prompt, task_kind, expected_artifacts, ctx)
    if precheck is not None and not precheck.get("ok"):
        dispatch_prompt = f"{dispatch_prompt}\n\n{_format_precheck_prompt_injection(precheck)}"
    invocation = Invocation(proj, provider, model, auth, kind=task_kind, prompt=dispatch_prompt,
                            inputs=input_relpaths, outputs=expected_artifacts, timeout=timeout,
                            profile=active_host_profile())
    decision = invocation.prepare()
    if decision["status"] != "PREPARED":
        return _ok(dict(schema="agenthub.mcp.dispatch-task/1", ok=False, status="BLOCKED",
                        task_kind=task_kind, reason_code=decision["reason_code"],
                        orchestration=decision, model_router=route["model_router"],
                        authority_snapshot=(authority_block(invocation.snapshot)
                                            if invocation.snapshot else None),
                        model_requests=0))
    if dry_run:
        return _ok({
            "schema": "agenthub.mcp.dispatch-task/1",
            "ok": True,
            "status": "DRY_RUN",
            "orchestration": decision,
            "task_kind": task_kind,
            "auth_tier": auth.get("auth_tier"),
            "auth_source": auth.get("auth_source"),
            "project": str(proj),
            "provider": provider,
            "model": model,
            "expected_artifacts": expected_artifacts,
            "inputs": input_relpaths,
            "git_context": ctx,
            "quota_status": {
                "auth_source": auth.get("auth_source"),
                "daily_budget": auth.get("daily_budget"),
                "launch_budget": auth.get("budget"),
            },
            "authority_snapshot": (authority_block(invocation.snapshot)
                              if invocation.snapshot else None),
            "model_router": route["model_router"],
            "model_requests": 0,
        })

    # Publish an unresolved marker before crossing the launch boundary.
    # A crash or failed final write must never imply permission to retry.
    sdir = _workflow_state_dir()
    record = dict(run_id=invocation.run_id, project=str(proj), created_at=utc_now(),
                  status="UNCERTAIN", reason_code="UNKNOWN_REQUIRES_RECONCILE")
    try:
        if sdir is None:
            raise OSError("missing data root")
        sdir.mkdir(parents=True, exist_ok=True)
        path = sdir / (invocation.run_id + ".json")
        atomic_write_json(path, record)
    except OSError:
        return _ok(dict(schema="agenthub.mcp.dispatch-task/1", ok=False, status="BLOCKED",
                        reason_code="STATE_UNAVAILABLE", model_requests=0))
    try:
        run_res = invocation.execute(proj, effort, delivery_tree)
        change_summary = _collect_change_summary(proj, expected_artifacts, run_res)
        quota_status = _post_run_quota_status(proj, provider, auth, run_res)
    except Exception:
        return _ok(dict(record, schema="agenthub.mcp.dispatch-task/1", ok=False,
                        model_requests=None, reconcile_required=True, replay_allowed=False))
    ok = run_res.get("status") == "RESULT_READY"
    out_payload: dict[str, Any] = {
        "schema": "agenthub.mcp.dispatch-task/1",
        "ok": ok,
        "status": run_res.get("status"),
        "orchestration": run_res["orchestration"],
        "reconcile_required": run_res["orchestration"]["reconcile_required"],
        "replay_allowed": run_res["orchestration"]["replay_allowed"],
        "task_kind": task_kind,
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
        "artifact_paths": change_summary["artifact_paths"],
        "artifacts": run_res.get("artifacts"),
        "change_summary": change_summary,
        "quota_status": quota_status,
        "git_context": ctx,
        "model_router": route["model_router"],
        "model_requests": run_res["model_requests"],
        "process_launches": run_res.get("process_launches"),
        "usage_accounting": run_res.get("usage_accounting"),
        "authority_snapshot": run_res.get("authority_snapshot"),
    }
    if precheck is not None:
        out_payload["precheck"] = precheck
    record.update(status=out_payload["status"], result=out_payload, finished_at=utc_now(),
                  reason_code=out_payload["reason_code"])
    try:
        atomic_write_json(path, record)
    except (OSError, TypeError, ValueError):
        return _ok(dict(schema=out_payload["schema"], ok=False, run_id=invocation.run_id,
                        status="UNCERTAIN", reason_code="STATE_WRITE_FAILED",
                        reconcile_required=True, replay_allowed=False,
                        model_requests=out_payload["model_requests"]))
    return _ok(out_payload)


def _workflow_state_dir(data_root: Path | None = None) -> Path | None:
    dr = data_root if data_root is not None else _resolve_data_root_safe()
    if dr is None:
        return None
    return dr / "state" / "mcp_workflows"


def _uncertain(record, reason="UNKNOWN_REQUIRES_RECONCILE"):
    return dict(record, status="UNCERTAIN", reason_code=reason,
                replay_allowed=False, reconcile_required=True)


def _persist_workflow_state(record: dict[str, Any], data_root: Path | None) -> bool:
    from tools.reliability.proc_lifecycle import creation_time

    run_id = str(record.get("run_id") or "")
    sdir = _workflow_state_dir(data_root)
    saved = dict(record, host_pid=os.getpid(), host_created=creation_time(os.getpid()))
    persisted = False
    if sdir is not None and _RUN_ID_RE.fullmatch(run_id):
        try:
            sdir.mkdir(parents=True, exist_ok=True)
            atomic_write_json(sdir / f"{run_id}.json", saved)
            persisted = True
        except (OSError, ValueError, TypeError):
            persisted = False
    if not persisted:
        # A lost state write is an UNKNOWN outcome: mark it UNCERTAIN with the
        # same anti-replay surface as every other uncertain projection, so a
        # caller can never read "no replay_allowed key" as "replay allowed".
        saved = _uncertain(saved, "WORKFLOW_STATE_WRITE_FAILED")
    with _ASYNC_TASKS_LOCK:
        _ASYNC_TASKS[(sdir, run_id)] = saved
    return persisted


def _historical_workflow(record: dict[str, Any]) -> dict[str, Any]:
    # JSON alone proves neither a live owner nor process exit. Never resubmit.
    if record.get("status") in ("QUEUED", "RUNNING"):
        return _uncertain(record, "WORKFLOW_OWNER_UNVERIFIED")
    return record


def _handle_ah_workflow_run(args: dict[str, Any]) -> dict[str, Any]:
    proj = _resolve_project_dir(args.get("project"))
    review_only = bool(args.get("review_only", False))
    auto_repair = bool(args.get("auto_repair", False))
    dry_run = bool(args.get("dry_run", False))
    task_kind = str(args.get("task_kind") or "coding").strip().lower()
    risk = str(args.get("risk") or "low").strip().lower()
    escalation_threshold = int(args.get("escalation_threshold", 2))
    if not 1 <= escalation_threshold <= 5:
        raise ValueError("escalation_threshold must be between 1 and 5")

    raw_review_art = args.get("review_artifact")
    review_artifact = ""
    if raw_review_art is None:
        review_artifact = "outputs/review_report.md"
    elif str(raw_review_art).strip():
        review_artifact = _safe_relpath(str(raw_review_art)) or ""
        if not review_artifact or _sensitive(review_artifact):
            raise ValueError(f"INVALID_REVIEW_ARTIFACT: {raw_review_art!r}")

    raw_expected = args.get("expected_artifacts") or []
    if not isinstance(raw_expected, list):
        raise ValueError("expected_artifacts must be a list of strings")
    expected_artifacts = _validate_relpath_list(raw_expected, "expected_artifacts")
    if not review_only and not expected_artifacts:
        raise ValueError("INPUT_INVALID: expected_artifacts is required unless review_only is true")
    if review_only and not review_artifact:
        raise ValueError("INPUT_INVALID: review_only requires a non-empty review_artifact")
    if review_only and auto_repair and not expected_artifacts:
        raise ValueError("INPUT_INVALID: auto_repair requires expected_artifacts")

    prompt = args.get("prompt")
    if not review_only and (not isinstance(prompt, str) or not prompt.strip()):
        raise ValueError("PROMPT_REQUIRED: prompt is required unless review_only is true")

    raw_inputs = args.get("inputs") or []
    explicit_inputs = _validate_relpath_list(raw_inputs, "inputs")

    timeout = int(args.get("timeout", 180))
    verify_timeout = int(args.get("verify_timeout", 120))
    if not 1 <= timeout <= 600:
        raise ValueError("timeout must be between 1 and 600 seconds")
    if not 1 <= verify_timeout <= 600:
        raise ValueError("verify_timeout must be between 1 and 600 seconds")

    verify_cmd = str(args.get("verify_cmd") or "").strip()
    if verify_cmd:
        _, block_code, block_detail = _validate_local_check_command(verify_cmd, proj, proj)
        if block_code:
            return _ok({
                "schema": "agenthub.mcp.workflow-run/1",
                "ok": False,
                "status": "BLOCKED",
                "reason_code": block_code,
                "reason_detail": block_detail,
                "model_requests": 0,
            })

    router_summary: dict[str, Any] = {}
    impl_route: dict[str, Any] | None = None
    if not review_only:
        impl_route = model_routing.resolve_provider_and_model(
            project=proj,
            provider=args.get("provider"),
            model=args.get("implement_model"),
            role=task_kind,
            risk=risk,
            goal=str(prompt or ""),
            files_touched=len(expected_artifacts) or 1,
        )
        router_summary["implement"] = impl_route["model_router"]
        if impl_route["blocked"]:
            return _ok({
                "schema": "agenthub.mcp.workflow-run/1",
                "ok": False,
                "status": "BLOCKED",
                "reason_code": impl_route["reason_code"],
                "reason_detail": impl_route["reason_detail"],
                "model_router": router_summary,
                "model_requests": 0,
            })

    rev_route: dict[str, Any] | None = None
    if review_artifact:
        rev_prov = impl_route["provider"] if impl_route is not None else args.get("provider")
        rev_route = model_routing.resolve_provider_and_model(
            project=proj,
            provider=rev_prov,
            model=args.get("review_model"),
            role="review",
            risk=risk,
            goal=str(args.get("review_focus") or prompt or ""),
            files_touched=len(expected_artifacts) or 1,
            needs_review=True,
        )
        router_summary["review"] = rev_route["model_router"]
        if rev_route["blocked"]:
            return _ok({
                "schema": "agenthub.mcp.workflow-run/1",
                "ok": False,
                "status": "BLOCKED",
                "reason_code": rev_route["reason_code"],
                "reason_detail": rev_route["reason_detail"],
                "model_router": router_summary,
                "model_requests": 0,
            })

    active_route = rev_route if review_only else impl_route
    assert active_route is not None
    provider = active_route["provider"]
    client_key = active_route["client_key"]
    implement_model = impl_route["model"] if impl_route is not None else str(args.get("implement_model") or "gemini-4-hydrogen-medium").strip()
    review_model = rev_route["model"] if rev_route is not None else str(args.get("review_model") or "claude-sonnet-5-5-medium").strip()

    primary_model = review_model if review_only else implement_model
    extra_models = None if review_only else ([review_model] if review_artifact else None)
    auth = provider_cli.inspect_project_authorization(
        proj,
        provider,
        client_key,
        primary_model,
        extra_models=extra_models,
        operation_kind="readonly_review" if review_only else "coding",
        inputs=explicit_inputs,
        expected_artifacts=[review_artifact] if review_only else expected_artifacts,
    )
    if not auth["authorized"]:
        return _ok({
            "schema": "agenthub.mcp.workflow-run/1",
            "ok": False,
            "status": "BLOCKED",
            "auth_tier": auth.get("auth_tier"),
            "auth_source": auth.get("auth_source"),
            "reason_code": auth["reason_code"],
            "reason_detail": "Fail-closed: owner authorization, active lease, or trust-root allowance is missing.",
            "blockers": auth["blockers"],
            "owner_action_command": auth["owner_action_command"],
            "model_router": router_summary,
            "model_requests": 0,
        })

    precheck_cmd = args.get("precheck_command")
    precheck: dict[str, Any] | None = None
    if precheck_cmd is not None and (not isinstance(precheck_cmd, str) or precheck_cmd.strip()):
        if dry_run:
            _, b_code, b_detail = _validate_local_check_command(precheck_cmd, proj, proj)
            if b_code:
                return _ok({
                    "schema": "agenthub.mcp.workflow-run/1",
                    "ok": False,
                    "status": "BLOCKED",
                    "reason_code": b_code,
                    "reason_detail": b_detail,
                    "model_router": router_summary,
                    "model_requests": 0,
                })
        else:
            precheck = _execute_local_check_core(
                str(proj),
                precheck_cmd,
                subdir=args.get("precheck_subdir"),
                timeout=int(args.get("precheck_timeout", 120)),
                max_chars=int(args.get("precheck_max_chars", 3000)),
            )
            if precheck["status"] == "BLOCKED":
                return _ok({
                    "schema": "agenthub.mcp.workflow-run/1",
                    "ok": False,
                    "status": "BLOCKED",
                    "reason_code": precheck.get("reason_code"),
                    "reason_detail": precheck.get("reason_detail"),
                    "precheck": precheck,
                    "model_router": router_summary,
                    "model_requests": 0,
                })
            if precheck.get("ok") and not review_only and task_kind in model_routing.PURE_FIX_ROLES:
                return _ok({
                    "schema": "agenthub.mcp.workflow-run/1",
                    "ok": True,
                    "status": "SHORT_CIRCUITED",
                    "auth_tier": auth.get("auth_tier"),
                    "auth_source": auth.get("auth_source"),
                    "reason_code": "PRECHECK_ALREADY_GREEN",
                    "reason_detail": "0-Token precheck passed for pure fix workflow; skipped model stages.",
                    "project": str(proj),
                    "provider": provider,
                    "implement_model": implement_model,
                    "review_model": review_model,
                    "precheck": precheck,
                    "model_router": router_summary,
                    "model_requests": 0,
                })

    planned_stages: list[str] = []
    if not review_only:
        planned_stages.append("implement")
    if verify_cmd:
        planned_stages.append("verify")
    if review_artifact:
        planned_stages.append("independent_review")
    if auto_repair:
        planned_stages.append("repair")
        if verify_cmd:
            planned_stages.append("final_verify")

    if dry_run:
        return _ok({
            "schema": "agenthub.mcp.workflow-run/1",
            "ok": True,
            "status": "DRY_RUN",
            "auth_tier": auth.get("auth_tier"),
            "auth_source": auth.get("auth_source"),
            "project": str(proj),
            "provider": provider,
            "implement_model": implement_model,
            "review_model": review_model,
            "planned_stages": planned_stages,
            "expected_artifacts": expected_artifacts,
            "review_artifact": review_artifact,
            "model_router": router_summary,
            "model_requests": 0,
        })

    from_git_diff = bool(args.get("from_git_diff", True))
    base_ref = args.get("base_ref")
    from_git_diff_val = ("AUTO" if not base_ref else str(base_ref)) if from_git_diff else None
    dep_summary_mode = str(args.get("dep_summary_mode") or git_context.DEFAULT_DEP_SUMMARY_MODE).strip().lower()
    review_focus = args.get("review_focus")
    if review_focus is not None:
        review_focus = str(review_focus)

    eff_prompt = prompt if isinstance(prompt, str) else None
    if eff_prompt and precheck is not None and not precheck.get("ok"):
        eff_prompt = f"{eff_prompt}\n\n{_format_precheck_prompt_injection(precheck)}"

    ns = argparse.Namespace(
        project=str(proj),
        prompt=eff_prompt,
        prompt_file=None,
        prompt_stdin=False,
        expected_artifact=expected_artifacts,
        input=explicit_inputs or None,
        from_git_diff=from_git_diff_val,
        max_diff_files=int(args.get("max_files", git_context.DEFAULT_MAX_FILES)),
        max_diff_bytes=int(args.get("max_total_bytes", git_context.DEFAULT_MAX_TOTAL_BYTES)),
        no_diff_deps=not bool(args.get("include_deps", True)),
        dep_summary_mode=dep_summary_mode,
        review_only=review_only,
        review_input=None,
        review_artifact=review_artifact,
        review_prompt_file=None,
        review_focus=review_focus,
        verify_cmd=verify_cmd or None,
        verify_timeout=verify_timeout,
        auto_repair=auto_repair,
        escalation_threshold=escalation_threshold,
        task_kind=task_kind,
        risk=risk,
        provider=provider,
        implement_model=implement_model,
        review_model=review_model,
        effort=args.get("effort"),
        grant_launches=10,
        hours=8,
        timeout=timeout,
        yes=False,
        test_harness=False,
    )

    run_id = f"wf-{secrets.token_hex(8)}"
    captured_data_root = _resolve_data_root_safe()
    now = utc_now()
    initial_state: dict[str, Any] = {
        "schema": "agenthub.mcp.task-record/1",
        "run_id": run_id,
        "status": "QUEUED",
        "project": str(proj),
        "provider": provider,
        "implement_model": implement_model,
        "review_model": review_model,
        "review_only": review_only,
        "planned_stages": planned_stages,
        "completed_stages": [],
        "current_stage": None,
        "failed_stage": None,
        "stages": {},
        "expected_artifacts": expected_artifacts,
        "final_report_path": review_artifact or None,
        "workflow_model_requests": 0,
        "budget_after": None,
        "model_router": router_summary,
        "precheck": precheck,
        "escalation": None,
        "reason_code": None,
        "reason_detail": None,
        "stderr_tail": "",
        "created_at": now,
        "updated_at": now,
        "finished_at": None,
    }
    if not _persist_workflow_state(initial_state, captured_data_root):
        return _ok(dict(schema="agenthub.mcp.workflow-run/1", status="BLOCKED", ok=False,
                        reason_code="STATE_UNAVAILABLE", model_requests=0))

    def _run_bg() -> None:
        state = dict(initial_state)

        def _on_stage(stage: str, stage_status: str, payload: dict[str, Any]) -> None:
            state["status"] = "RUNNING"
            state["updated_at"] = utc_now()
            if stage_status == "RUNNING":
                state["current_stage"] = stage
            else:
                if stage not in state["completed_stages"]:
                    state["completed_stages"] = [*state["completed_stages"], stage]
                if "result" in payload:
                    stages_copy = dict(state.get("stages") or {})
                    stages_copy[stage] = payload["result"]
                    state["stages"] = stages_copy
                if payload.get("model_requests") is not None:
                    state["workflow_model_requests"] = int(payload["model_requests"])
            _persist_workflow_state(state, captured_data_root)

        try:
            with contextlib.redirect_stdout(sys.stderr):
                res = provider_cli.cmd_workflow_run(ns, progress_callback=_on_stage)
            state["status"] = str(res.get("status") or "FAILED")
            state["current_stage"] = None
            state["failed_stage"] = res.get("failed_stage")
            state["stages"] = res.get("stages") or state.get("stages") or {}
            state["workflow_model_requests"] = res.get("model_requests")
            state["budget_after"] = res.get("budget_after")
            state["escalation"] = res.get("escalation")
            state["reason_code"] = res.get("reason_code")
            state["reason_detail"] = res.get("reason_detail") or res.get("detail")
            state["stderr_tail"] = res.get("stderr_tail") or ""
            state["updated_at"] = utc_now()
            state["finished_at"] = state["updated_at"]
        except Exception as exc:
            state["status"] = "FAILED"
            state["current_stage"] = None
            state["reason_code"] = type(exc).__name__
            state["reason_detail"] = str(exc)
            state["updated_at"] = utc_now()
            state["finished_at"] = state["updated_at"]
        _persist_workflow_state(state, captured_data_root)

    thread = threading.Thread(target=_run_bg, name=f"ah-{run_id}", daemon=True)
    thread.start()

    return _ok({
        "schema": "agenthub.mcp.workflow-run/1",
        "ok": True,
        "status": "ACCEPTED",
        "run_id": run_id,
        "poll_tool": "ah_task_status",
        "auth_tier": auth.get("auth_tier"),
        "auth_source": auth.get("auth_source"),
        "project": str(proj),
        "planned_stages": planned_stages,
        "expected_artifacts": expected_artifacts,
        "review_artifact": review_artifact or None,
        "model_router": router_summary,
        "precheck": precheck,
        "model_requests": 0,
    })


def _load_workflow_record(run_id: str) -> dict[str, Any] | None:
    sdir = _workflow_state_dir()
    if sdir is None:
        return None
    with _ASYNC_TASKS_LOCK:
        mem = _ASYNC_TASKS.get((sdir, run_id))
        if mem is not None:
            return dict(mem)
    parallel = run_id.startswith("parallel-")
    directory = sdir.parent.parent / "parallel" if parallel else sdir
    try:
        disk = read_json(directory / f"{run_id}.json", default=None)
    except (OSError, ValueError):
        return _uncertain(dict(run_id=run_id), "STATE_UNREADABLE")
    if not isinstance(disk, dict) or disk.get("run_id") != run_id:
        return None
    if disk.get("status") in ("QUEUED", "RUNNING"):
        # Disk JSON is a historical observation, never a live-ownership proof.
        # A live host_pid still does not prove the workflow is still queued.
        return _historical_workflow(disk)
    if parallel:
        return dict(disk, result=disk)
    if run_id.startswith("mcp-") and disk.get("status") != "UNCERTAIN":
        payload = disk.get("result")
        if (not isinstance(payload, dict) or payload.get("run_id") != run_id
                or payload.get("status") != disk.get("status")):
            return _uncertain(dict(run_id=run_id), "STATE_INCONSISTENT")
    return disk


def _handle_ah_task_status(args: dict[str, Any]) -> dict[str, Any]:
    raw_run_id = args.get("run_id")
    include_stages = bool(args.get("include_stages", True))

    if raw_run_id is None or not str(raw_run_id).strip():
        records: dict[str, dict[str, Any]] = {}
        sdir = _workflow_state_dir()
        if sdir is not None:
            for directory, pattern in ((sdir, "wf-*.json"), (sdir, "mcp-*.json"),
                                       (sdir.parent.parent / "parallel", "parallel-*.json")):
                for fp in directory.glob(pattern):
                    if _RUN_ID_RE.fullmatch(fp.stem):
                        record = _load_workflow_record(fp.stem)
                        if record:
                            records[fp.stem] = record
        ordered = sorted(records.values(), key=lambda x: str(x.get("created_at") or ""), reverse=True)[:20]
        tasks = [
            {
                "run_id": r.get("run_id"),
                "status": r.get("status"),
                "reason_code": r.get("reason_code"),
                "project": r.get("project"),
                "current_stage": r.get("current_stage"),
                "completed_stages": r.get("completed_stages") or [],
                "planned_stages": r.get("planned_stages") or [],
                "final_report_path": r.get("final_report_path"),
                "created_at": r.get("created_at"),
                "finished_at": r.get("finished_at"),
            }
            for r in ordered
        ]
        return _ok({
            "schema": "agenthub.mcp.task-status/1",
            "ok": True,
            "read_only": True,
            "tasks": tasks,
            "count": len(tasks),
            "model_requests": 0,
        })

    run_id = str(raw_run_id).strip()
    if not _RUN_ID_RE.fullmatch(run_id):
        raise ValueError(f"INVALID_RUN_ID: {raw_run_id!r}")

    rec = _load_workflow_record(run_id)
    if rec is None:
        raise FileNotFoundError(f"TASK_NOT_FOUND: {run_id}")

    planned = list(rec.get("planned_stages") or [])
    completed = list(rec.get("completed_stages") or [])
    final_report_rel = rec.get("final_report_path")
    final_report_exists = False
    if final_report_rel and rec.get("project"):
        try:
            cand = Path(str(rec["project"])) / str(final_report_rel)
            final_report_exists = cand.is_file()
        except Exception:
            final_report_exists = False

    out: dict[str, Any] = {
        "schema": "agenthub.mcp.task-status/1",
        "ok": True,
        "read_only": True,
        "run_id": run_id,
        "status": rec.get("status"),
        "project": rec.get("project"),
        "current_stage": rec.get("current_stage"),
        "planned_stages": planned,
        "completed_stages": completed,
        "failed_stage": rec.get("failed_stage"),
        "progress": {
            "completed": len(completed),
            "total": len(planned),
        },
        "final_report_path": final_report_rel,
        "final_report_exists": final_report_exists,
        "expected_artifacts": rec.get("expected_artifacts") or [],
        "workflow_model_requests": rec.get("workflow_model_requests"),
        "budget_after": rec.get("budget_after"),
        "model_router": rec.get("model_router"),
        "precheck": rec.get("precheck"),
        "escalation": rec.get("escalation"),
        "reason_code": rec.get("reason_code"),
        "reason_detail": rec.get("reason_detail"),
        "stderr_tail": rec.get("stderr_tail") or "",
        "created_at": rec.get("created_at"),
        "updated_at": rec.get("updated_at"),
        "finished_at": rec.get("finished_at"),
        "model_requests": 0,
    }
    if "result" in rec:
        out["result"] = rec["result"]
    if rec.get("status") == "UNCERTAIN":
        out.update(replay_allowed=False, reconcile_required=True)
    if include_stages:
        out["stages"] = rec.get("stages") or {}
    return _ok(out)


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    args = arguments if isinstance(arguments, dict) else {}
    try:
        with contextlib.redirect_stdout(sys.stderr):
            if (name in ("ah_authorize_check", "ah_dispatch_task", "ah_parallel_dispatch",
                          "ah_workflow_run") and
                    {"verified", "approval_epoch", "authority_snapshot", "authority",
                     "permission_state", "quota_state", "identity_state"} & args.keys()):
                return _fail("INPUT_INVALID", "authority fields are host-only")
            if name.startswith("ah_job_"):
                return _handle_ah_job(name, args)
            if name == "ah_status":
                return _handle_ah_status(args)
            if name == "ah_execution_resources":
                return _handle_ah_execution_resources(args)
            if name == "ah_authorize_check":
                return _handle_ah_authorize_check(args)
            if name == "ah_review_git_diff":
                return _handle_ah_review_git_diff(args)
            if name == "ah_read_review_report":
                return _handle_ah_read_review_report(args)
            if name == "ah_run_local_check":
                return _handle_ah_run_local_check(args)
            if name == "ah_parallel_dispatch":
                return _ok(parallel_dispatch.run(args, sys.modules[__name__]))
            if name == "ah_dispatch_task":
                return _handle_ah_dispatch_task(args)
            if name == "ah_workflow_run":
                return _handle_ah_workflow_run(args)
            if name == "ah_task_status":
                return _handle_ah_task_status(args)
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


def serve(profile=None) -> int:
    """Run the stdio loop with one host profile chosen by the caller.

    ``None`` means the product profile.  The E03 acceptance launcher calls this
    with a SyntheticHostProfile; no stdio flag or JSON-RPC field can select it.
    """
    global _HOST_PROFILE
    _HOST_PROFILE = profile if profile is not None else ProductHostProfile()
    _force_utf8_stdio()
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
                    "AgentHub MCP v0.7.0: discover execution resources (ah_execution_resources), "
                    "check host/lease status (ah_status, ah_authorize_check), "
                    "run 0-token local checks (ah_run_local_check), dispatch bounded coding/test/fix "
                    "tasks (ah_dispatch_task, ah_parallel_dispatch), run cached git-diff reviews (ah_review_git_diff, "
                    "ah_read_review_report), and launch/poll async workflows (ah_workflow_run, "
                    "ah_task_status). Fail-closed: never bypasses owner leases or trust-roots."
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


def main(argv: list[str] | None = None) -> int:
    """The product entry point. Always the production host profile."""
    parser = argparse.ArgumentParser(description="AgentHub Thin Stdio MCP Server")
    parser.parse_args(argv)
    return serve(ProductHostProfile())


if __name__ == "__main__":
    raise SystemExit(main())
