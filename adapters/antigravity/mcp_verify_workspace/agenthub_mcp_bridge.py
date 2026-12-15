#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compliant MCP stdio JSON-RPC 2.0 wrapper over product_acceptance/mcp_tool/mcp_server.py.

Silently ignores JSON-RPC notifications (messages without ``id``, such as
``notifications/initialized``) per MCP spec, and delegates ``tools/list`` and
``tools/call`` to the read-only sandboxed AgentHub local tool server.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

MCP_SERVER_PATH = Path(__file__).resolve().with_name("mcp_server.py")


def _load_mcp_server():
    spec = importlib.util.spec_from_file_location("agenthub_pa_mcp_server", MCP_SERVER_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    parser = argparse.ArgumentParser(description="Compliant stdio MCP bridge for AgentHub local safe tools")
    default_root = str(Path(__file__).resolve().parent / "sandbox")
    parser.add_argument("--root", default=default_root, help="Sandboxed root directory")
    args = parser.parse_args()

    root_abs = os.path.abspath(args.root)
    if not os.path.isdir(root_abs):
        sys.stderr.write(f"sandbox root missing: {root_abs}\n")
        return 2

    srv = _load_mcp_server()
    validate, root_abs = srv.make_validator(root_abs)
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

        # JSON-RPC 2.0 notifications omit "id" (e.g., notifications/initialized) and MUST NOT get a response.
        if "id" not in req or req.get("id") is None:
            if req.get("method") == "notifications/shutdown":
                break
            continue

        req_id = req["id"]
        method = req.get("method")
        params = req.get("params") if isinstance(req.get("params"), dict) else {}

        if method == "initialize":
            proto = str(params.get("protocolVersion") or srv.PROTOCOL_VERSION)
            result = {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "agenthub-local-safe-mcp", "version": "1.0.0"},
                "instructions": "Local sandboxed read-only AgentHub MCP test tools (ping, list_dir, read_text, sha256_file).",
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": srv.TOOL_DEFINITIONS}
        elif method == "resources/list":
            result = {"resources": []}
        elif method == "prompts/list":
            result = {"prompts": []}
        elif method == "tools/call":
            tool_name = params.get("name")
            if not isinstance(tool_name, str):
                result = srv._fail("INVALID_TOOL_NAME", "name must be a string")
            else:
                result = srv.call_tool(tool_name, params.get("arguments") or {}, validate, root_abs)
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
