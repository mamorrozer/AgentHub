"""MCP stdio 服务器（JSON-RPC 2.0，逐行）。

实现方法：
- initialize / notifications/initialized / ping / shutdown
- tools/list（12 个工具契约）
- tools/call（统一走 ComputerUseSession）
- agenthub/status、agenthub/capabilities（扩展只读方法）

启动：python -m agenthub_cu.mcp_server --policy config/default_policy.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

from .contracts import SERVER_NAME, SERVER_VERSION, TOOL_NAMES, tools_list
from .errors import CuError
from .session import create_session

PROTOCOL_VERSION = "2024-11-05"


def _log(message: str):
    print("[agenthub-cu] %s" % message, file=sys.stderr, flush=True)


class McpServer:
    def __init__(self, policy_path=None, *, backend="auto", session_id=None,
                 task_id="k05-mcp-task", workspace_root=None, isolated=False,
                 allow_foreground=False, context=None):
        self.policy_path = policy_path
        self.backend_name = backend
        self.session_id = session_id or ("mcp-%d" % int(time.time()))
        self.task_id = task_id
        self.workspace_root = workspace_root
        self.isolated = isolated
        self.allow_foreground = allow_foreground
        self.context = context or {}
        self.session = None
        self.shutdown_requested = False

    def _session(self):
        if self.session is None:
            self.session = create_session(
                self.policy_path, backend_name=self.backend_name,
                session_id=self.session_id, task_id=self.task_id,
                workspace_root=self.workspace_root,
                isolated_environment=self.isolated,
                allow_foreground=self.allow_foreground, context=self.context)
        return self.session

    # -- JSON-RPC ---------------------------------------------------------
    def handle(self, message: dict) -> dict | None:
        method = message.get("method")
        msg_id = message.get("id")
        params = message.get("params") or {}
        is_notification = "id" not in message

        if method == "initialize":
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False},
                                 "logging": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": ("AgentHub K05 通用 Computer Use Worker。默认只操作白名单窗口，"
                                 "不抢占前台焦点；坐标为目标窗口客户区。"),
            }
            return None if is_notification else _ok(msg_id, result)
        if method in ("notifications/initialized", "initialized"):
            return None
        if method == "ping":
            return None if is_notification else _ok(msg_id, {})
        if method == "tools/list":
            return _ok(msg_id, {"tools": tools_list()})
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") or {}
            return _ok(msg_id, self._call_tool(str(name), arguments))
        if method == "agenthub/status":
            try:
                return _ok(msg_id, self._session().status())
            except CuError as exc:
                return _err(msg_id, -32000, exc.code, exc.to_dict())
        if method == "agenthub/capabilities":
            session = self._session()
            return _ok(msg_id, session.backend.capabilities())
        if method == "shutdown":
            self.shutdown_requested = True
            return _ok(msg_id, {"ok": True})
        if method == "exit":
            self.shutdown_requested = True
            return None
        if is_notification:
            return None
        return _err(msg_id, -32601, "METHOD_NOT_FOUND", {"method": method})

    def _call_tool(self, name: str, arguments: dict) -> dict:
        try:
            content = self._session().call(name, arguments)
            return {"content": [{"type": "text", "text": json.dumps(content,
                                                                   ensure_ascii=False)}],
                    "structuredContent": content, "isError": False}
        except CuError as exc:
            return {"content": [{"type": "text", "text": json.dumps(exc.to_dict(),
                                                                   ensure_ascii=False)}],
                    "structuredContent": {"error": exc.to_dict()}, "isError": True}
        except Exception as exc:  # noqa: BLE001
            detail = {"code": "INTERNAL", "detail": repr(exc),
                      "trace": traceback.format_exc(limit=3)}
            return {"content": [{"type": "text", "text": json.dumps(detail,
                                                                    ensure_ascii=False)}],
                    "structuredContent": {"error": detail}, "isError": True}

    def close(self):
        if self.session:
            self.session.close()


def _ok(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _err(msg_id, code, message, data=None):
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": msg_id, "error": error}


def serve(server: McpServer, stdin=None, stdout=None):
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            stdout.write(json.dumps(_err(None, -32700, "PARSE_ERROR")) + "\n")
            stdout.flush()
            continue
        try:
            response = server.handle(message)
        except CuError as exc:
            response = _err(message.get("id"), -32000, exc.code, exc.to_dict())
        except Exception as exc:  # noqa: BLE001
            response = _err(message.get("id"), -32603, "INTERNAL", {"detail": repr(exc)})
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()
        if server.shutdown_requested:
            break
    server.close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="agenthub-cu-mcp")
    parser.add_argument("--policy", default=None)
    parser.add_argument("--backend", default="auto",
                        choices=["auto", "win32", "synthetic", "fixture",
                                 "guest_agent", "client_native"])
    parser.add_argument("--session-id", default=None)
    parser.add_argument("--task-id", default="k05-mcp-task")
    parser.add_argument("--workspace-root", default=None)
    parser.add_argument("--isolated", action="store_true",
                        help="声明当前是已授权隔离客体（VМ/沙箱）")
    parser.add_argument("--allow-foreground", action="store_true",
                        help="允许前台合成输入（仍受策略与隔离环境双重限制）")
    parser.add_argument("--client-registry", default=None)
    parser.add_argument("--guest-agent-url", default=None)
    parser.add_argument("--guest-agent-secret", default=None)
    parser.add_argument("--guest-agent-capability", default=None)
    args = parser.parse_args(argv)
    context = {"client_registry": args.client_registry,
               "guest_agent_url": args.guest_agent_url,
               "guest_agent_secret": args.guest_agent_secret,
               "guest_agent_capability": args.guest_agent_capability}
    server = McpServer(args.policy, backend=args.backend, session_id=args.session_id,
                       task_id=args.task_id, workspace_root=args.workspace_root,
                       isolated=args.isolated, allow_foreground=args.allow_foreground,
                       context={k: v for k, v in context.items() if v})
    _log("serving %s %s (backend=%s)" % (SERVER_NAME, SERVER_VERSION, args.backend))
    serve(server)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
