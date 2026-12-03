"""命令行入口。所有命令输出单行/多行 JSON，便于机器与人工共用。"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agenthub_ws.controller import WorkspaceManager  # noqa: E402


def emit(obj: dict, code: int = 0) -> int:
    print(json.dumps(obj, ensure_ascii=False, indent=2))
    return code


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="agenthub-ws", description="K04 AI Workspace Manager")
    ap.add_argument("--registry", default=os.path.join(ROOT, "config", "workspaces.json"))
    sub = ap.add_subparsers(dest="cmd", required=True)

    def with_ws(name: str, helptext: str):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--ws", required=True, help="workspace name")
        return p

    sub.add_parser("list", help="list_workspaces")
    p = sub.add_parser("status", help="workspace_status")
    p.add_argument("--ws", default=None)
    with_ws("check", "connection_check")
    with_ws("info", "guest_info")
    with_ws("agent-start", "guest_agent_start")
    with_ws("agent-stop", "guest_agent_stop")
    p = with_ws("screenshot", "screenshot")
    p.add_argument("--out", default=None)
    p = with_ws("click", "click inside guest")
    p.add_argument("--x", type=int, required=True)
    p.add_argument("--y", type=int, required=True)
    p = with_ws("file-put", "upload to guest inbox")
    p.add_argument("--local", required=True)
    p.add_argument("--name", default=None)
    p = with_ws("file-get", "download from guest outbox")
    p.add_argument("--name", required=True)
    p.add_argument("--local", required=True)
    p = with_ws("stop", "emergency_stop")
    p.add_argument("--reason", default="operator emergency stop")
    p.add_argument("--power-off", action="store_true")
    with_ws("pause", "pause guest input")
    with_ws("resume", "resume guest input")
    p = with_ws("vm-start", "start real VM (needs approval)")
    p = with_ws("vm-stop", "stop real VM (needs approval)")
    p = with_ws("vm-suspend", "suspend real VM (needs approval)")

    p = sub.add_parser("approve", help="approval workflow")
    p.add_argument("action", choices=["request", "grant", "list", "deny"])
    p.add_argument("--id", default=None)
    p.add_argument("--code", default=None)
    p.add_argument("--action-name", dest="action_name", default=None)
    p.add_argument("--target", default=None)

    p = sub.add_parser("panel", help="start side-screen workbench")
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--workspace", default="sim-guest-01")
    p.add_argument("--no-browser", action="store_true")

    p = sub.add_parser("demo", help="end-to-end synthetic acceptance")
    p.add_argument("--out", default=os.path.join(ROOT, "evidence", "demo"))

    args = ap.parse_args(argv)
    mgr = WorkspaceManager(ROOT, args.registry)

    try:
        if args.cmd == "list":
            return emit(mgr.list_workspaces())
        if args.cmd == "status":
            return emit(mgr.workspace_status(args.ws))
        if args.cmd == "check":
            env = mgr.connection_check(args.ws)
            return emit(env, 0 if env["ok"] else 1)
        if args.cmd == "info":
            env = mgr.guest_info(args.ws)
            return emit(env, 0 if env["ok"] else 1)
        if args.cmd == "agent-start":
            env = mgr.guest_agent_start(args.ws)
            return emit(env, 0 if env["ok"] else (2 if env["data"].get("error_code") == "E_APPROVAL_REQUIRED" else 1))
        if args.cmd == "agent-stop":
            env = mgr.guest_agent_stop(args.ws)
            return emit(env, 0 if env["ok"] else 2)
        if args.cmd == "screenshot":
            env, png, meta = mgr.screenshot(args.ws)
            if env["ok"]:
                out = args.out or os.path.join(ROOT, "runtime", f"shot_{args.ws}.png")
                with open(out, "wb") as fh:
                    fh.write(png)
                env["data"]["saved_to"] = out
            return emit(env, 0 if env["ok"] else 1)
        if args.cmd == "click":
            env = mgr.click(args.ws, args.x, args.y)
            return emit(env, 0 if env["ok"] else 1)
        if args.cmd == "file-put":
            env = mgr.file_exchange(args.ws, "put", args.local, args.name)
            return emit(env, 0 if env["ok"] else 1)
        if args.cmd == "file-get":
            env = mgr.file_exchange(args.ws, "get", args.local, args.name)
            return emit(env, 0 if env["ok"] else 1)
        if args.cmd == "stop":
            return emit(mgr.emergency_stop(args.ws, args.reason, args.power_off))
        if args.cmd == "pause":
            return emit(mgr.pause(args.ws))
        if args.cmd == "resume":
            return emit(mgr.resume(args.ws))
        if args.cmd == "vm-start":
            env = mgr.vm_action(args.ws, "vm.start")
            return emit(env, 0 if env["ok"] else 2)
        if args.cmd == "vm-stop":
            env = mgr.vm_action(args.ws, "vm.stop")
            return emit(env, 0 if env["ok"] else 2)
        if args.cmd == "vm-suspend":
            env = mgr.vm_action(args.ws, "vm.suspend")
            return emit(env, 0 if env["ok"] else 2)
        if args.cmd == "approve":
            if args.action == "request":
                if not args.action_name or not args.target:
                    return emit({"ok": False, "error_code": "E_USAGE",
                                 "hint": "approve request --action-name vm.start --target <workspace>"}, 2)
                return emit(mgr.request_approval(args.action_name, args.target))
            if args.action == "grant":
                if not args.id or not args.code:
                    return emit({"ok": False, "error_code": "E_USAGE",
                                 "hint": "approve grant --id ap_xxxx --code 123456"}, 2)
                env = mgr.grant_approval(args.id, args.code)
                return emit(env, 0 if env["ok"] else 1)
            if args.action == "deny":
                mgr.approvals.deny(args.id or "", "operator denied")
                return emit({"ok": True, "denied": args.id})
            return emit({"ok": True, "pending": [a.to_dict() for a in mgr.approvals.pending()]})
        if args.cmd == "panel":
            from agenthub_ws.panel import run_panel
            return run_panel(mgr, port=args.port, workspace=args.workspace,
                             open_browser=not args.no_browser)
        if args.cmd == "demo":
            from agenthub_ws.demo import run_demo
            return emit(run_demo(mgr, args.out))
    except Exception as exc:
        return emit({"ok": False, "error_code": "E_CLI", "reason": repr(exc)}, 1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
