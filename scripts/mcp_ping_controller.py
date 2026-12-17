#!/usr/bin/env python
"""Controller MCP 黑盒自检：initialize / tools/list / tools/call（stdio JSON-RPC 2.0）。

只用标准库，不需要任何账号或在线模型。用法：

    python scripts/mcp_ping_controller.py --root <发行根> [--project <项目>] [--json <输出>]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _ask(proc, payload: dict):
    proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    return json.loads(line) if line else None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="AgentHub Controller MCP ping")
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--project", default="")
    parser.add_argument("--json", default="")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    server = root / "src" / "personal" / "controller" / "mcp_server.py"
    if not server.is_file():
        print("[MCP][ERROR] 找不到 Controller MCP：%s" % server)
        return 2

    started = time.time()
    proc = subprocess.Popen(
        [sys.executable, "-B", "-u", str(server)],
        cwd=str(root),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": os.pathsep.join((str(root / "src"), str(root)))},
    )
    doc = {"ok": False, "root": str(root), "server": str(server)}
    try:
        init = _ask(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                           "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "agenthub-mcp-ping", "version": "1.0"}}})
        doc["initialize"] = init
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.flush()

        listing = _ask(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = ((listing or {}).get("result") or {}).get("tools") or []
        doc["tool_count"] = len(tools)
        doc["tool_names"] = [t.get("name") for t in tools]

        call = _ask(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                           "params": {"name": "agenthub_list_projects",
                                      "arguments": {"project": args.project} if args.project else {}}})
        doc["call"] = call
        info = (init or {}).get("result", {}).get("serverInfo") or {}
        doc["ok"] = bool(info.get("name") and len(tools) >= 18 and (call or {}).get("result") is not None)
        print("[MCP] initialize: server=%s version=%s protocol=%s" % (
            info.get("name"), info.get("version"),
            ((init or {}).get("result") or {}).get("protocolVersion")))
        print("[MCP] tools/list: %d 个工具" % len(tools))
        print("[MCP] tools/call agenthub_list_projects: %s" % ("OK" if (call or {}).get("result") is not None else "FAILED"))
    except Exception as exc:  # noqa: BLE001
        doc["error"] = "%s: %s" % (type(exc).__name__, exc)
        print("[MCP][ERROR] %s" % doc["error"])
    finally:
        for payload in ({"jsonrpc": "2.0", "id": 4, "method": "shutdown"},):
            try:
                proc.stdin.write(json.dumps(payload) + "\n")
                proc.stdin.flush()
            except Exception:
                pass
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
        doc["stderr_tail"] = (proc.stderr.read() or "")[-800:] if proc.stderr else ""
        doc["elapsed_seconds"] = round(time.time() - started, 3)
        if args.json:
            target = Path(args.json)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print("[MCP] 证据：%s" % target)
        print("[MCP] %s" % ("PASS" if doc.get("ok") else "FAIL"))
    return 0 if doc.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
