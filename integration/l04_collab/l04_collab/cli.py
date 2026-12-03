# -*- coding: utf-8 -*-
"""Command line for the L04 collaboration layer.

    python -m l04_collab.cli --project <dir> prepare --workflow <json>
    python -m l04_collab.cli --project <dir> run
    python -m l04_collab.cli --project <dir> status --brief
    python -m l04_collab.cli --project <dir> reconcile --step ID --by x --reason y [--launch-evidence]
    python -m l04_collab.cli --project <dir> repair --step ID --reason y [--agent c]
    python -m l04_collab.cli --project <dir> delta [--cursor N]
    python -m l04_collab.cli --project <dir> route --role review --workflow <json>

Output is one JSON object; exit code 3 when ``ok`` is false.
"""
from __future__ import annotations

import argparse
import json
import sys

from l04_collab import orchestrator, paths, state


def _emit(payload, as_json=True):
    print(json.dumps(payload, ensure_ascii=False, indent=None if as_json else 2))


def build_parser():
    parser = argparse.ArgumentParser(prog="l04-collab")
    parser.add_argument("--project", required=True)
    parser.add_argument("--json", action="store_true", default=True)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("prepare")
    p.add_argument("--workflow", required=True)
    p.add_argument("--no-reuse", action="store_true")
    p.add_argument("--replace", action="store_true")

    p = sub.add_parser("run")
    p.add_argument("--workflow", default=None)
    p.add_argument("--max-concurrency", type=int, default=None)
    p.add_argument("--no-resume", action="store_true")

    p = sub.add_parser("status")
    p.add_argument("--brief", action="store_true")

    p = sub.add_parser("reconcile")
    p.add_argument("--step", required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--launch-evidence", action="store_true")

    p = sub.add_parser("repair")
    p.add_argument("--step", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--agent", default=None)

    p = sub.add_parser("rerun")
    p.add_argument("--step", required=True)
    p.add_argument("--reason", required=True)

    p = sub.add_parser("delta")
    p.add_argument("--cursor", type=int, default=0)

    p = sub.add_parser("sessions")
    p.add_argument("--client", default="")

    p = sub.add_parser("route")
    p.add_argument("--workflow", required=True)
    p.add_argument("--role", required=True)
    p.add_argument("--mode", default=None)
    p.add_argument("--task-id", default="")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    project = args.project
    try:
        if args.command == "prepare":
            engine = orchestrator.Orchestrator(project, args.workflow)
            return _emit(engine.prepare(replace=args.replace, reuse=not args.no_reuse))
        if args.command == "run":
            engine = orchestrator.Orchestrator(project, args.workflow,
                                               max_concurrency=args.max_concurrency)
            if args.workflow:
                engine.prepare(replace=False)
            return _emit(engine.run(resume=not args.no_resume))
        if args.command == "status":
            doc = orchestrator.core.load_state(project)
            payload = {"ok": True, "project": str(project),
                       "plan": (doc.get("config") or {}).get("l04_plan"),
                       "review": doc.get("review"), "budget": doc.get("budget")}
            if not args.brief:
                payload["steps"] = [{"step_id": s["step_id"], "role": s.get("role"),
                                     "agent": s.get("agent"), "status": s["status"],
                                     "attempt": s.get("attempt"),
                                     "reason_code": s.get("reason_code"),
                                     "artifacts": [a.get("path") for a in
                                                   s.get("artifacts") or []]}
                                    for s in doc.get("steps") or []]
            return _emit(payload)
        if args.command == "reconcile":
            engine = orchestrator.Orchestrator(project)
            return _emit(engine.reconcile(args.step, by=args.by, reason=args.reason,
                                          launch_evidence=args.launch_evidence))
        if args.command == "repair":
            engine = orchestrator.Orchestrator(project)
            return _emit(engine.repair(args.step, reason=args.reason, agent=args.agent))
        if args.command == "rerun":
            engine = orchestrator.Orchestrator(project)
            return _emit(engine.rerun(args.step, reason=args.reason))
        if args.command == "delta":
            engine = orchestrator.Orchestrator(project)
            return _emit(engine.delta(args.cursor))
        if args.command == "sessions":
            from l04_collab import context
            return _emit(context.session_decision(project, args.client))
        if args.command == "route":
            from l04_collab import registry, routing
            workflow = registry.validate(orchestrator.load_workflow(args.workflow))["workflow"]
            return _emit(routing.route(project, workflow, role=args.role,
                                       mode=args.mode, task_id=args.task_id))
        raise ValueError("unknown command %r" % args.command)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        _emit({"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}})
        return 3


if __name__ == "__main__":
    paths.bootstrap()
    raise SystemExit(main(sys.argv[1:]))
