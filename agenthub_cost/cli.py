# -*- coding: utf-8 -*-
"""``python -m agenthub_cost.cli`` - offline inspection commands.

Every command prints JSON so a report or a test can consume it directly.
Nothing here launches a worker or sends a model request.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow ``python agenthub_cost/cli.py``
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agenthub_cost import (  # noqa: E402
    benchmark, buckets, context, integration, limits, meter, panel,
    policy as policy_mod, session,
)


def _workflow(args):
    if not getattr(args, "workflow", None):
        return None
    path = Path(args.workflow)
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _policy(args):
    return policy_mod.load(getattr(args, "project", None), workflow=_workflow(args))


def cmd_policy(args):
    return policy_mod.describe(_policy(args))


def cmd_plan(args):
    workflow = _workflow(args)
    task = json.loads(Path(args.task).read_text(encoding="utf-8-sig")) if args.task else (
        (workflow or {}).get("task") or {})
    if args.task_id:
        task["task_id"] = args.task_id
    result = integration.plan_task(args.project, task, workflow=workflow,
                                   policy=_policy(args), need=args.need)
    return result


def cmd_session(args):
    return session.choose(args.project, client=args.client, task_id=args.task_id,
                          policy=_policy(args))


def cmd_context(args):
    return context.memory_slice(args.project, need=args.need,
                                max_chars=args.max_chars,
                                scope=_policy(args).get("context", {}).get("memory_scope"))


def cmd_audit(args):
    snapshot = meter.quota_snapshot(args.project)
    sessions = {}
    path = Path(args.project) / ".agenthub_personal" / "sessions" / "client_sessions.json"
    if path.is_file():
        sessions = json.loads(path.read_text(encoding="utf-8-sig"))
    return buckets.inspect(snapshot, _policy(args), sessions=sessions)


def cmd_limits(args):
    return limits.report(args.project, launch_root=args.launch_root, policy=_policy(args))


def cmd_meter(args):
    return meter.collect(args.project, policy=_policy(args),
                         launch_root=args.launch_root)


def cmd_panel(args):
    written = panel.write(args.project, out_dir=args.out, policy=_policy(args),
                          launch_root=args.launch_root)
    written.pop("panel", None)
    return written


def cmd_bench(args):
    result = benchmark.run(args.baseline, policy=_policy(args), out_dir=args.out)
    return {"schema": result["schema"], "headline": result["headline"],
            "claims": result["claims"], "baseline_root": result["baseline_root"],
            "out_dir": str(Path(args.out).resolve())}


def cmd_handoff(args):
    workflow = _workflow(args)
    task = (workflow or {}).get("task") or {}
    packet = integration.handoff_packet(
        args.project, task_id=args.task_id or task.get("task_id"),
        summary=args.summary or workflow.get("goal") if workflow else args.summary,
        pointers=args.pointer or [])
    return {"packet": packet,
            "path": integration.write_handoff(args.project, packet)}


def build_parser():
    parser = argparse.ArgumentParser(prog="agenthub_cost",
                                     description="AgentHub N05 low-cost mode (offline)")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p, project_required=True):
        if project_required:
            p.add_argument("--project", required=True)
        p.add_argument("--workflow")
        return p

    p = common(sub.add_parser("policy"))
    p.set_defaults(func=cmd_policy)

    p = common(sub.add_parser("plan"))
    p.add_argument("--task", help="task JSON file; defaults to workflow.task")
    p.add_argument("--task-id")
    p.add_argument("--need", help="what the step needs from project memory")
    p.set_defaults(func=cmd_plan)

    p = common(sub.add_parser("session"))
    p.add_argument("--client")
    p.add_argument("--task-id")
    p.set_defaults(func=cmd_session)

    p = common(sub.add_parser("context"))
    p.add_argument("--need")
    p.add_argument("--max-chars", type=int, default=2400)
    p.set_defaults(func=cmd_context)

    p = common(sub.add_parser("audit"))
    p.set_defaults(func=cmd_audit)

    p = common(sub.add_parser("limits"))
    p.add_argument("--launch-root")
    p.set_defaults(func=cmd_limits)

    p = common(sub.add_parser("meter"))
    p.add_argument("--launch-root")
    p.set_defaults(func=cmd_meter)

    p = common(sub.add_parser("panel"))
    p.add_argument("--out")
    p.add_argument("--launch-root")
    p.set_defaults(func=cmd_panel)

    p = common(sub.add_parser("bench"))
    p.add_argument("--baseline", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_bench)

    p = common(sub.add_parser("handoff"))
    p.add_argument("--task-id")
    p.add_argument("--summary")
    p.add_argument("--pointer", action="append")
    p.set_defaults(func=cmd_handoff)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = args.func(args)
    except Exception as exc:  # noqa: BLE001 - CLI reports a typed failure
        print(json.dumps({"ok": False, "error": "%s: %s"
                          % (type(exc).__name__, exc)}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
