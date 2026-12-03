#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AgentHub Controller CLI for Antigravity Leader & automated workflows.

Usage:
    python -X utf8 -m personal.controller.cli --json <command> ...
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from personal.controller import controller, handoff_contract, session_index  # noqa: E402


def _emit(payload: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def _load_specs(raw: str) -> list[dict]:
    p = Path(raw)
    if p.is_file():
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    else:
        data = json.loads(raw)
    if isinstance(data, dict) and isinstance(data.get("steps"), list):
        return data["steps"]
    if isinstance(data, list):
        return data
    raise ValueError("specs must be a JSON array or {\"steps\": [...]}")


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument("--json", action="store_true", help="Compact single-line JSON output")
    common.add_argument("--project", help="Project path (relative to workspace or absolute)")

    parser = argparse.ArgumentParser(
        prog="agenthub-controller",
        description="AgentHub Leader Controller CLI",
    )
    parser.add_argument("--json", action="store_true", default=False)
    parser.add_argument("--project", default=None)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("projects", parents=[common], help="List registered AgentHub projects")

    p = sub.add_parser("collab-capabilities", parents=[common],
                       help="Report whether the optional L04 collaboration layer is installed")

    p = sub.add_parser("collab-prepare", parents=[common],
                       help="Plan a collaboration workflow through the L04 layer")
    p.add_argument("--workflow", required=True)
    p.add_argument("--replace", action="store_true")
    p.add_argument("--no-reuse", action="store_true")

    p = sub.add_parser("collab-run", parents=[common],
                       help="Execute a prepared L04 collaboration plan")
    p.add_argument("--workflow", default=None)
    p.add_argument("--max-concurrency", type=int, default=None)
    p.add_argument("--no-resume", action="store_true")

    p = sub.add_parser("collab-report", parents=[common],
                       help="Report an L04 collaboration run")

    p = sub.add_parser("read", parents=[common], help="Read project state and optional handoff")
    p.add_argument("--with-handoff", action="store_true")

    p = sub.add_parser("init", parents=[common], help="Initialize an AgentHub project")
    p.add_argument("--goal", required=True)

    p = sub.add_parser("create", parents=[common], help="Create task DAG from --goal or --specs")
    p.add_argument("--goal", default="")
    p.add_argument("--specs", default="", help="JSON string or path to JSON specs file")
    p.add_argument("--mode", default="balanced", choices=["fast", "balanced", "deep"])
    p.add_argument("--constraint", action="append", default=[])
    p.add_argument("--replace", action="store_true")
    p.add_argument("--auto-assign", action="store_true")

    p = sub.add_parser("schedule-preview", parents=[common], help="Preview critical-path & capability assignment")
    p.add_argument("--specs", required=True)

    p = sub.add_parser("dispatch", parents=[common], help="Dispatch ready DAG steps")
    p.add_argument("--wait", action="store_true")
    p.add_argument("--timeout", type=int, default=900)
    p.add_argument("--step", action="append", default=[])

    p = sub.add_parser("batch-dispatch", parents=[common], help="Dispatch multiple projects concurrently")
    p.add_argument("--projects", nargs="+", required=True)
    p.add_argument("--max-concurrent", type=int, default=2)
    p.add_argument("--no-wait", action="store_true")
    p.add_argument("--timeout", type=int, default=900)

    p = sub.add_parser("status", parents=[common], help="Get live project/step status")
    p.add_argument("--brief", action="store_true")

    p = sub.add_parser("artifacts", parents=[common], help="Get verified artifact list & optional content")
    p.add_argument("--step", default=None)
    p.add_argument("--content", action="store_true")
    p.add_argument("--max-chars", type=int, default=4000)

    p = sub.add_parser("cancel", parents=[common], help="Cancel active dispatch")
    p.add_argument("--grace", type=float, default=3.0)

    p = sub.add_parser("resume", parents=[common], help="Resume paused/cancelled steps (never auto-replays UNCERTAIN)")
    p.add_argument("--no-reopen-cancelled", action="store_true")
    p.add_argument("--wait", action="store_true")

    p = sub.add_parser("reconcile", parents=[common], help="Explicitly reconcile an UNCERTAIN step")
    p.add_argument("--step", required=True)
    p.add_argument("--by", default="leader")
    p.add_argument("--reason", required=True)

    p = sub.add_parser("repair", parents=[common], help="Explicitly repair a FAILED/BLOCKED step")
    p.add_argument("--step", required=True)
    p.add_argument("--prompt", required=True)
    p.add_argument("--agent", default=None)
    p.add_argument("--model", default=None)

    sub.add_parser("summarize", parents=[common], help="Summarize execution outcomes & telemetry")
    sub.add_parser("sessions", parents=[common], help="Show per-client session resume index")

    p = sub.add_parser("handoff", parents=[common], help="Build compact worker handoff contract for a step")
    p.add_argument("--step", required=True)
    p.add_argument("--max-chars", type=int, default=2400)

    p = sub.add_parser("capabilities", parents=[common], help="Probe client adapter capabilities")
    p.add_argument("--include-models", action="store_true")

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))
    cmd = args.command
    try:
        if cmd == "projects":
            res = controller.list_projects()
        elif cmd == "capabilities":
            res = controller.client_capabilities(include_models=args.include_models)
        elif cmd == "collab-capabilities":
            from personal.controller import collaboration
            res = collaboration.available()
        elif cmd == "batch-dispatch":
            res = controller.dispatch_projects_batch(
                args.projects,
                max_concurrent_projects=args.max_concurrent,
                wait=not args.no_wait,
                timeout=args.timeout,
            )
        else:
            if not args.project:
                raise ValueError("--project is required for command: %s" % cmd)
            if cmd == "collab-prepare":
                from personal.controller import collaboration
                res = collaboration.prepare(args.project, args.workflow,
                                            replace=args.replace,
                                            reuse=not args.no_reuse)
            elif cmd == "collab-run":
                from personal.controller import collaboration
                res = collaboration.run(args.project, args.workflow,
                                        max_concurrency=args.max_concurrency,
                                        resume=not args.no_resume)
            elif cmd == "collab-report":
                from personal.controller import collaboration
                res = collaboration.report(args.project)
            elif cmd == "read":
                res = controller.project_read(args.project, with_handoff=args.with_handoff)
            elif cmd == "init":
                res = controller.project_init(args.project, args.goal)
            elif cmd == "create":
                if args.specs:
                    specs = _load_specs(args.specs)
                    res = controller.task_create(
                        args.project,
                        specs,
                        replace=args.replace,
                        goal=args.goal or None,
                        auto_assign=args.auto_assign,
                    )
                elif args.goal:
                    res = controller.create_from_goal(
                        args.project,
                        args.goal,
                        mode=args.mode,
                        constraints=args.constraint,
                        auto_assign=args.auto_assign,
                        replace=args.replace or True,
                    )
                else:
                    raise ValueError("either --specs or --goal is required")
            elif cmd == "schedule-preview":
                res = controller.assignment_preview(args.project, _load_specs(args.specs))
            elif cmd == "dispatch":
                res = controller.dispatch_batch(
                    args.project,
                    wait=args.wait,
                    step_ids=args.step or None,
                    timeout=args.timeout,
                )
            elif cmd == "status":
                res = controller.status(args.project, brief=args.brief)
            elif cmd == "artifacts":
                res = controller.artifacts(
                    args.project,
                    step_id=args.step,
                    include_content=args.content,
                    max_chars=args.max_chars,
                )
            elif cmd == "cancel":
                res = controller.cancel(args.project, grace=args.grace)
            elif cmd == "resume":
                res = controller.resume(
                    args.project,
                    reopen_cancelled=not args.no_reopen_cancelled,
                    wait=args.wait,
                )
            elif cmd == "reconcile":
                res = controller.reconcile(args.project, args.step, by=args.by, reason=args.reason)
            elif cmd == "repair":
                res = controller.repair(args.project, args.step, args.prompt, agent=args.agent, model=args.model)
            elif cmd == "summarize":
                res = controller.summarize(args.project)
            elif cmd == "sessions":
                res = controller.sessions(args.project)
            elif cmd == "handoff":
                p = controller._proj(args.project)
                state = controller.core.load_state(p)
                step = next((s for s in state["steps"] if s["step_id"] == args.step), None)
                if step is None:
                    raise ValueError(f"unknown step_id: {args.step}")
                res = handoff_contract.build_worker_handoff(p, step, max_chars=args.max_chars)
            else:
                raise ValueError(f"unknown command: {cmd}")
        _emit(res, as_json)
        if isinstance(res, dict) and res.get("ok") is False:
            return 3
        return 0
    except Exception as exc:  # noqa: BLE001
        _emit({"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}}, as_json)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
