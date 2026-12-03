#!/usr/bin/env python3
"""AgentHub V1.0 personal unified CLI.

The CLI and the local panel both call personal.core; there is no separate task
state.  Every query supports --json for machine consumers.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import json
import os
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from personal import core  # noqa: E402


def emit(payload, as_json: bool, raw: bool = False) -> None:
    if raw and not as_json:
        print(payload)
        return
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="single-line JSON output")
    parser = argparse.ArgumentParser(prog="agenthub-personal", description="AgentHub V1.0 personal mainline")
    parser.add_argument("--project", help="independent project directory")
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("project-init", aliases=["init"], parents=[common])
    p.add_argument("--goal", required=True)
    p = sub.add_parser("plan", parents=[common])
    p.add_argument("--agents", help="comma-separated agent ids")
    p.add_argument("--parallel", type=int)
    p.add_argument("--timeout", type=int, dest="timeout_seconds")
    p.add_argument("--budget", type=int)
    sub.add_parser("run", parents=[common])
    sub.add_parser("status", parents=[common])
    p = sub.add_parser("logs", parents=[common])
    p.add_argument("--step")
    p = sub.add_parser("artifacts", parents=[common])
    p.add_argument("--step")
    p = sub.add_parser("control", parents=[common])
    p.add_argument("action", choices=["pause", "resume", "stop"])
    p = sub.add_parser("review", parents=[common])
    p.add_argument("--step", help="accepted for compatibility; evidence binding is authoritative")
    p.add_argument("--decision", required=True, choices=["ACCEPTED", "REJECTED"])
    p.add_argument("--evidence", required=True)
    p = sub.add_parser("reconcile", parents=[common])
    p.add_argument("--step", required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--reason", required=True)
    sub.add_parser("doctor", parents=[common])
    p = sub.add_parser("panel", parents=[common])
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)

    # ---- V1.4 智能工作台 ----
    sub.add_parser("modes", parents=[common])
    p = sub.add_parser("chat", parents=[common])
    p.add_argument("--text", required=True, help="自然语言目标")
    p.add_argument("--mode", default="balanced", choices=["fast", "balanced", "deep"])
    p.add_argument("--attach", action="append", default=[], help="附件路径（可重复）")
    p.add_argument("--constraint", action="append", default=[], help="约束（可重复）")
    p.add_argument("--name", default="", help="项目显示名（新建时使用）")
    p.add_argument("--session", default="", help="继续已有会话 id")
    p = sub.add_parser("plan-show", parents=[common])
    p = sub.add_parser("plan-revise", parents=[common])
    p.add_argument("--instruction", required=True)
    sub.add_parser("plan-apply", parents=[common])
    sub.add_parser("plan-discard", parents=[common])
    p = sub.add_parser("execute", parents=[common])
    p.add_argument("--mode", default="", choices=["", "fast", "balanced", "deep"])
    p.add_argument("--repair", type=int, default=None, help="覆盖最大自动修复轮数")
    p.add_argument("--session", default="")
    sub.add_parser("home", parents=[common])
    p = sub.add_parser("memory", parents=[common])
    p.add_argument("--query", default="")
    p.add_argument("--limit", type=int, default=20)
    sub.add_parser("sessions", parents=[common])
    sub.add_parser("resume", parents=[common])
    p = sub.add_parser("import", parents=[common])
    p.add_argument("--source", required=True, help="外部工程目录")
    p.add_argument("--name", default="", help="显示名")
    p.add_argument("--goal", default=None, help="目标（默认从 README/pyproject 推断）")
    p.add_argument("--mode", default="copy", choices=["copy", "link"])
    p.add_argument("--folder", default="", help="projects 下的目录名")
    p = sub.add_parser("tool", parents=[common])
    p.add_argument("--tool", required=True,
                   choices=["run_tests", "git_diff", "analyze", "mcp_setup", "mcp_probe"])
    p.add_argument("--arg", action="append", default=[], help="key=value 形式参数")
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))
    cmd = args.command
    try:
        if cmd == "doctor":
            result = core.doctor()
            emit(result, as_json)
            return 0 if result.get("personal_ready") else 3
        if cmd == "panel":
            if args.host not in ("127.0.0.1", "localhost"):
                raise ValueError("Panel must bind to 127.0.0.1 only")
            from personal.panel.server import main as panel_main  # lazy import
            return panel_main(args.host, args.port)
        # ---- V1.4：不依赖既有项目的命令 ----
        if cmd == "modes":
            from personal.v14 import modes
            emit(modes.describe(), as_json)
            return 0
        if cmd == "import":
            from personal.v14 import projects
            result = projects.import_external(args.source, args.name, args.goal,
                                              args.mode, args.folder or None)
            emit(result, as_json)
            return 0
        if cmd == "chat":
            from personal.v14 import conversation
            result = conversation.chat(project=args.project, text=args.text, mode=args.mode,
                                       attachments=args.attach, constraints=args.constraint,
                                       display_name=args.name, session_id=args.session)
            emit({"session_id": result["session_id"], "project": result["project"],
                  "mode": result["mode"], "created": result["created"],
                  "imported": result["imported"], "reply": result["reply"],
                  "preview": result["preview"], "draft_id": result["draft"]["id"]}, as_json)
            return 0

        project = None
        if args.project:
            # U07: the CLI passes its own cwd explicitly; the resolver never
            # reads the process cwd on its own.
            from agenthub_project_identity import Resolver
            try:
                project = Path(Resolver().resolve(args.project, cwd=os.getcwd())["state_root"])
            except Exception as exc:  # noqa: BLE001
                emit({"ok": False, "error": str(exc),
                      "code": getattr(exc, "code", "E_PROJECT_IDENTITY"),
                      "project": args.project}, as_json)
                return 2
        if cmd == "home":
            from personal.v14 import dashboard
            emit(dashboard.overview() if project is None else dashboard.home(project), as_json)
            return 0
        if project is None:
            raise ValueError("--project is required for this command")
        if cmd in ("project-init", "init"):
            from personal.controller import controller as _controller
            result = _controller.project_init(str(project), args.goal)
        elif cmd == "plan":
            agents = [a for a in (args.agents or "").split(",") if a.strip()]
            result = core.plan_configure(project, agents or None, args.parallel,
                                         args.timeout_seconds, args.budget)
        elif cmd == "run":
            result = core.dispatch(project)
        elif cmd == "status":
            result = core.status(project)
        elif cmd == "logs":
            text = core.logs(project, args.step)
            emit({"logs": text}, as_json, raw=True)
            return 0
        elif cmd == "artifacts":
            result = core.artifacts(project, args.step)
        elif cmd == "control":
            result = core.set_control(project, args.action)
        elif cmd == "review":
            result = core.apply_review(project, args.decision, Path(args.evidence))
        elif cmd == "reconcile":
            result = core.reconcile_manual(project, args.step, args.by, args.reason)
        elif cmd == "plan-show":
            from personal.v14 import conversation, planner
            draft = conversation.load_draft(project)
            emit({"draft": draft, "preview": planner.summarize_for_user(draft)}, as_json)
            return 0
        elif cmd == "plan-revise":
            from personal.v14 import conversation
            result = conversation.revise(project, args.instruction)
            emit({"changes": result["changes"], "preview": result["preview"]}, as_json)
            return 0
        elif cmd == "plan-apply":
            from personal.v14 import conversation
            result = conversation.apply(project, mode=args.mode if hasattr(args, "mode") else "")
            emit(result, as_json)
            return 0
        elif cmd == "plan-discard":
            from personal.v14 import conversation
            emit(conversation.discard(project), as_json)
            return 0
        elif cmd == "execute":
            from personal.v14 import conversation
            result = conversation.execute(project, mode=args.mode, repair_rounds=args.repair,
                                          session_id=args.session)
            emit(result, as_json)
            return 0 if result.get("status") in ("COMPLETED", "COMPLETED_REVIEW_REQUIRED") else 5
        elif cmd == "memory":
            from personal.v14 import memory
            emit(memory.recall(project, args.query, limit=args.limit), as_json)
            return 0
        elif cmd == "sessions":
            from personal.v14 import sessions
            emit(sessions.list_sessions(project), as_json)
            return 0
        elif cmd == "resume":
            from personal.v14 import sessions
            emit(sessions.resume(project), as_json)
            return 0
        elif cmd == "tool":
            from personal.v14 import tools
            payload = {}
            for item in args.arg or []:
                if "=" in item:
                    key, value = item.split("=", 1)
                    payload[key.strip()] = value.strip()
            emit(tools.dispatch(project, args.tool, payload), as_json)
            return 0
        else:
            raise ValueError(f"Unknown command: {cmd}")
        emit(result, as_json)
        if isinstance(result, dict) and result.get("status") in ("FAILED", "BLOCKED"):
            return 4
        if isinstance(result, dict) and result.get("status") == "PARTIAL":
            return 5
        return 0
    except Exception as exc:
        emit({"error": {"type": type(exc).__name__, "message": str(exc)}}, as_json)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
