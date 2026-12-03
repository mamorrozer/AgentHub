"""K05 命令行：最小可用入口。

  python -m agenthub_cu.cli status
  python -m agenthub_cu.cli capabilities --out evidence/capabilities.json
  python -m agenthub_cu.cli call list_windows --json '{"filter":"AgentHub"}'
  python -m agenthub_cu.cli call screenshot --json '{"target":"AgentHub CU Probe"}'
  python -m agenthub_cu.cli call launch_allowed_app --json '{"app_id":"fixture_probe"}'
  python -m agenthub_cu.cli selftest --live
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .contracts import SERVER_NAME, SERVER_VERSION, TOOL_NAMES
from .errors import CuError
from .session import create_session


def _print(document):
    print(json.dumps(document, ensure_ascii=False, indent=2))


def _session(args):
    context = {}
    if getattr(args, "client_registry", None):
        context["client_registry"] = args.client_registry
    if getattr(args, "guest_agent_url", None):
        context["guest_agent_url"] = args.guest_agent_url
    if getattr(args, "guest_agent_secret", None):
        context["guest_agent_secret"] = args.guest_agent_secret
    if getattr(args, "guest_agent_capability", None):
        context["guest_agent_capability"] = args.guest_agent_capability
    return create_session(args.policy, backend_name=args.backend,
                          session_id=args.session_id, task_id=args.task_id,
                          workspace_root=args.workspace_root,
                          isolated_environment=args.isolated,
                          allow_foreground=args.allow_foreground,
                          context=context)


def cmd_status(args):
    session = _session(args)
    try:
        session.open()
        _print({"server": SERVER_NAME, "version": SERVER_VERSION,
                **session.status(), "tools": list(TOOL_NAMES)})
    finally:
        session.close()
    return 0


def cmd_capabilities(args):
    from .backends import build_backends
    from .backends.base import CapabilityMatrix
    from .policy import Policy
    policy = Policy.load(args.policy)
    context = {"isolated_environment": args.isolated,
               "allow_foreground": args.allow_foreground}
    if args.client_registry:
        context["client_registry"] = args.client_registry
    matrix = CapabilityMatrix(build_backends(policy, backend_name="auto",
                                             context=context)).document()
    matrix["at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(matrix, ensure_ascii=False, indent=2) + "\n",
                                  encoding="utf-8")
        matrix["written_to"] = args.out
    _print(matrix)
    return 0


def cmd_call(args):
    session = _session(args)
    payload = json.loads(args.json) if args.json else {}
    try:
        result = session.call(args.tool, payload)
        _print({"ok": True, "tool": args.tool, "result": result})
        return 0
    except CuError as exc:
        _print({"ok": False, "tool": args.tool, "error": exc.to_dict()})
        return 2
    finally:
        session.close()


def cmd_selftest(args):
    """最短自检：枚举 -> 截图 -> 读 UI 树 -> 输入 -> 按键 -> 停止。"""
    session = _session(args)
    steps = []
    try:
        session.open()
        target = args.target
        windows = session.call("list_windows", {"filter": "AgentHub CU Probe"})
        steps.append({"step": "list_windows", "ok": True, "count": windows["count"]})
        if not windows["count"]:
            if args.live:
                launched = session.call("launch_allowed_app", {"app_id": "fixture_probe"})
                steps.append({"step": "launch", "ok": True,
                              "pid": launched.get("pid")})
                time.sleep(1.0)
                target = launched.get("title") or args.target
            else:
                raise CuError("SELFTEST_NO_FIXTURE", "未发现 fixture 窗口；--live 可自动启动")
        shot = session.call("screenshot", {"target": target})
        steps.append({"step": "screenshot", "ok": True,
                      "screenshot_id": shot["screenshot_id"], "path": shot["path"]})
        tree = session.call("read_ui_tree", {"target": target, "max_depth": 3})
        steps.append({"step": "read_ui_tree", "ok": True,
                      "nodes": tree.get("node_count")})
        typed = session.call("type_text", {"target": target, "text": args.text,
                                           "replace": True})
        steps.append({"step": "type_text", "ok": True, "typed": typed["typed"]})
        key = session.call("press_key", {"target": target, "key": "TAB"})
        steps.append({"step": "press_key", "ok": True, "key": key["key"]})
        _print({"ok": True, "session": session.session_id, "steps": steps})
        return 0
    except CuError as exc:
        _print({"ok": False, "steps": steps, "error": exc.to_dict()})
        return 2
    finally:
        session.close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="agenthub-cu")
    parser.add_argument("--policy", default=None)
    parser.add_argument("--backend", default="auto",
                        choices=["auto", "win32", "synthetic", "fixture",
                                 "guest_agent", "client_native"])
    parser.add_argument("--session-id", default=None)
    parser.add_argument("--task-id", default="k05-cli-task")
    parser.add_argument("--workspace-root", default=None)
    parser.add_argument("--isolated", action="store_true")
    parser.add_argument("--allow-foreground", action="store_true")
    parser.add_argument("--client-registry", default=None)
    parser.add_argument("--guest-agent-url", default=None)
    parser.add_argument("--guest-agent-secret", default=None)
    parser.add_argument("--guest-agent-capability", default=None)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status")
    cap = sub.add_parser("capabilities")
    cap.add_argument("--out", default=None)
    call = sub.add_parser("call")
    call.add_argument("tool", choices=list(TOOL_NAMES))
    call.add_argument("--json", default="{}")
    self_test = sub.add_parser("selftest")
    self_test.add_argument("--live", action="store_true")
    self_test.add_argument("--target", default="AgentHub CU Probe")
    self_test.add_argument("--text", default="K05-SELFTEST")
    args = parser.parse_args(argv)
    handler = {"status": cmd_status, "capabilities": cmd_capabilities,
               "call": cmd_call, "selftest": cmd_selftest}[args.command]
    return handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
