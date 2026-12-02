#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compliant JSON-RPC 2.0 stdio MCP Server for AgentHub Leader Controller.

Exposes AgentHub project reading, task creation, batch dispatch, status,
artifact retrieval, cancel, resume, summarize, scheduling, session index,
and compact handoff tools to Antigravity without modifying global MCP config.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from personal.controller import controller, handoff_contract  # noqa: E402
from personal.controller import VERSION as CONTROLLER_VERSION  # noqa: E402

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "agenthub-controller-mcp", "version": CONTROLLER_VERSION}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "agenthub_list_projects",
        "description": "List registered AgentHub projects with status counts.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "agenthub_read_project",
        "description": "Read an AgentHub project's goal, step statuses, budget, and optional compact TASK41 handoff.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "with_handoff": {"type": "boolean"},
            },
            "required": ["project"],
        },
    },
    {
        "name": "agenthub_create_task",
        "description": "Create or replace tasks in an AgentHub project from explicit step specs or a natural-language goal.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "goal": {"type": "string"},
                "specs": {"type": "array", "items": {"type": "object"}},
                "mode": {"type": "string", "enum": ["fast", "balanced", "deep"]},
                "constraints": {"type": "array", "items": {"type": "string"}},
                "replace": {"type": "boolean"},
                "auto_assign": {"type": "boolean"},
            },
            "required": ["project"],
        },
    },
    {
        "name": "agenthub_dispatch_batch",
        "description": "Dispatch ready steps for one project or multiple projects concurrently.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "projects": {"type": "array", "items": {"type": "string"}},
                "step_ids": {"type": "array", "items": {"type": "string"}},
                "wait": {"type": "boolean"},
                "timeout": {"type": "integer"},
                "max_concurrent_projects": {"type": "integer"},
            },
        },
    },
    {
        "name": "agenthub_get_status",
        "description": "Get live status of a project's steps, active processes, and items needing attention.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "brief": {"type": "boolean"},
            },
            "required": ["project"],
        },
    },
    {
        "name": "agenthub_get_artifacts",
        "description": "List and SHA-256 verify artifacts for a project or step, with optional bounded text preview.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "step_id": {"type": "string"},
                "include_content": {"type": "boolean"},
                "max_chars": {"type": "integer"},
            },
            "required": ["project"],
        },
    },
    {
        "name": "agenthub_cancel",
        "description": "Cancel an active AgentHub dispatch; mid-flight steps become UNCERTAIN (never fabricated).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "grace": {"type": "number"},
            },
            "required": ["project"],
        },
    },
    {
        "name": "agenthub_resume",
        "description": "Resume paused or cancelled steps; UNCERTAIN steps are never auto-replayed.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "reopen_cancelled": {"type": "boolean"},
                "wait": {"type": "boolean"},
            },
            "required": ["project"],
        },
    },
    {
        "name": "agenthub_reconcile",
        "description": "Explicitly reconcile an UNCERTAIN step before resuming.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "step_id": {"type": "string"},
                "by": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["project", "step_id", "reason"],
        },
    },
    {
        "name": "agenthub_summarize",
        "description": "Summarize project completion, verified artifacts, telemetry, and honest token status.",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string"}},
            "required": ["project"],
        },
    },
    {
        "name": "agenthub_sessions",
        "description": "Retrieve per-client session resume index for a project.",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string"}},
            "required": ["project"],
        },
    },
    {
        "name": "agenthub_memory_handoff",
        "description": "Build a compact worker handoff contract (task ID, file refs, memory summary) for a step.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "step_id": {"type": "string"},
                "max_chars": {"type": "integer"},
            },
            "required": ["project", "step_id"],
        },
    },
    {
        "name": "agenthub_client_capabilities",
        "description": "List external worker capabilities, health, and TASK46 adapter extension status.",
        "inputSchema": {
            "type": "object",
            "properties": {"include_models": {"type": "boolean"}},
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


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    args = arguments if isinstance(arguments, dict) else {}
    if task45_tools is not None:
        try:
            handled, response = task45_tools.call(name, args, sys.modules[__name__])
            if handled:
                return response
        except Exception as exc:  # noqa: BLE001 - an extension bug must be visible
            return _fail("TASK45_EXTENSION_ERROR",
                         "%s: %s" % (type(exc).__name__, exc))
    try:
        if name == "agenthub_list_projects":
            return _ok(controller.list_projects())
        if name == "agenthub_client_capabilities":
            return _ok(controller.client_capabilities(include_models=bool(args.get("include_models", False))))
        if name == "agenthub_read_project":
            return _ok(controller.project_read(args["project"], with_handoff=bool(args.get("with_handoff", False))))
        if name == "agenthub_create_task":
            proj = args["project"]
            if args.get("specs"):
                res = controller.task_create(
                    proj,
                    args["specs"],
                    replace=bool(args.get("replace", False)),
                    goal=args.get("goal"),
                    auto_assign=bool(args.get("auto_assign", False)),
                    entrypoint="mcp",
                )
            elif args.get("goal"):
                res = controller.create_from_goal(
                    proj,
                    args["goal"],
                    mode=str(args.get("mode") or "balanced"),
                    constraints=args.get("constraints"),
                    auto_assign=bool(args.get("auto_assign", True)),
                    replace=bool(args.get("replace", True)),
                    entrypoint="mcp",
                )
            else:
                return _fail("INVALID_ARGUMENT", "specs or goal is required")
            return _ok(res)
        if name == "agenthub_dispatch_batch":
            if args.get("projects"):
                return _ok(controller.dispatch_projects_batch(
                    args["projects"],
                    max_concurrent_projects=int(args.get("max_concurrent_projects", 2)),
                    wait=bool(args.get("wait", True)),
                    timeout=int(args.get("timeout", 900)),
                ))
            if not args.get("project"):
                return _fail("INVALID_ARGUMENT", "project or projects is required")
            return _ok(controller.dispatch_batch(
                args["project"],
                wait=bool(args.get("wait", False)),
                step_ids=args.get("step_ids"),
                timeout=int(args.get("timeout", 900)),
            ))
        if name == "agenthub_get_status":
            return _ok(controller.status(args["project"], brief=bool(args.get("brief", False))))
        if name == "agenthub_get_artifacts":
            return _ok(controller.artifacts(
                args["project"],
                step_id=args.get("step_id"),
                include_content=bool(args.get("include_content", False)),
                max_chars=int(args.get("max_chars", 4000)),
            ))
        if name == "agenthub_cancel":
            return _ok(controller.cancel(args["project"], grace=float(args.get("grace", 3.0))))
        if name == "agenthub_resume":
            return _ok(controller.resume(
                args["project"],
                reopen_cancelled=bool(args.get("reopen_cancelled", True)),
                wait=bool(args.get("wait", False)),
            ))
        if name == "agenthub_reconcile":
            return _ok(controller.reconcile(
                args["project"],
                args["step_id"],
                by=str(args.get("by") or "leader"),
                reason=args["reason"],
            ))
        if name == "agenthub_summarize":
            return _ok(controller.summarize(args["project"]))
        if name == "agenthub_sessions":
            return _ok(controller.sessions(args["project"]))
        if name == "agenthub_memory_handoff":
            p = controller._proj(args["project"])
            state = controller.core.load_state(p)
            step = next((s for s in state["steps"] if s["step_id"] == args["step_id"]), None)
            if step is None:
                return _fail("UNKNOWN_STEP", f"unknown step_id: {args['step_id']}")
            return _ok(handoff_contract.build_worker_handoff(p, step, max_chars=int(args.get("max_chars", 2400))))
        return _fail("UNKNOWN_TOOL", f"Unknown tool: {name}")
    except KeyError as exc:
        return _fail("MISSING_ARGUMENT", f"Missing required argument: {exc}")
    except Exception as exc:  # noqa: BLE001
        return _fail("CONTROLLER_ERROR", f"{type(exc).__name__}: {exc}")


def write_project_mcp_config(project_dir: str | Path, *, python_exe: str | None = None) -> Path:
    """Write <project>/.agents/mcp_config.json without touching global MCP config."""
    proj = Path(project_dir).resolve()
    target = proj / ".agents" / "mcp_config.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    existing: dict[str, Any] = {}
    if target.is_file():
        try:
            existing = json.loads(target.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            existing = {}
    servers = existing.setdefault("mcpServers", {})
    servers["agenthub-controller"] = {
        "command": python_exe or sys.executable,
        "args": ["-u", str(Path(__file__).resolve())],
        "env": {"PYTHONUTF8": "1", "PYTHONPATH": str(ROOT), "AGY_CLI_DISABLE_AUTO_UPDATE": "true"},
    }
    target.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


try:
    from personal.controller import task45_tools
except Exception:  # noqa: BLE001 - the base server must remain usable alone
    task45_tools = None

if task45_tools is not None:
    TOOL_DEFINITIONS = TOOL_DEFINITIONS + task45_tools.EXTRA_TOOLS


def main() -> int:
    parser = argparse.ArgumentParser(description="AgentHub Controller MCP stdio JSON-RPC 2.0 server")
    parser.parse_args()
    shutdown_requested = False

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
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
            result: dict[str, Any] = {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": "AgentHub Leader Controller MCP: manage projects, tasks, dispatch, status, artifacts, cancel, resume, and summaries.",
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
            err = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
            sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        if shutdown_requested:
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
