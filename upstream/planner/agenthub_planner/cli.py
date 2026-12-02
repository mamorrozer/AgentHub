# -*- coding: utf-8 -*-
"""CLI entrypoint for AgentHub Intelligent Project Planner."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .ai_planner import generate_plan
from .dag_bridge import apply_plan_to_project, approve_plan, execute_plan, save_plan_artifact
from .incremental import replan_incremental
from .panel_api import create_server
from .scanner import scan_project
from .validator import repair_plan, validate_plan


def _dump(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AgentHub Intelligent Project Planner CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan")
    p_scan.add_argument("--project", required=True)

    p_plan = sub.add_parser("plan")
    p_plan.add_argument("--project", required=True)
    p_plan.add_argument("--goal", required=True)
    p_plan.add_argument("--mode", default="review_first", choices=["review_first", "auto_execute"])
    p_plan.add_argument("--planner-mode", default="auto", choices=["auto", "ai", "local_heuristic"])
    p_plan.add_argument("--budget-cap", type=int, default=None)
    p_plan.add_argument("--max-parallel", type=int, default=None)
    p_plan.add_argument("--prefer-executable-agents", action="store_true")

    p_replan = sub.add_parser("replan")
    p_replan.add_argument("--project", required=True)
    p_replan.add_argument("--change-type", default="goal_change", choices=["goal_change", "defect_repair"])
    p_replan.add_argument("--description", required=True)
    p_replan.add_argument("--failed-step", default=None)
    p_replan.add_argument("--mode", default="review_first", choices=["review_first", "auto_execute"])
    p_replan.add_argument("--prefer-executable-agents", action="store_true")

    p_val = sub.add_parser("validate")
    p_val.add_argument("--plan-file", required=True)
    p_val.add_argument("--repair", action="store_true")

    p_app = sub.add_parser("approve")
    p_app.add_argument("--project", required=True)
    p_app.add_argument("--execute", action="store_true")
    p_app.add_argument("--incremental", action="store_true")

    p_exec = sub.add_parser("execute")
    p_exec.add_argument("--project", required=True)
    p_exec.add_argument("--incremental", action="store_true")

    p_srv = sub.add_parser("serve")
    p_srv.add_argument("--port", type=int, default=8775)

    args = parser.parse_args(argv)
    if args.cmd == "scan":
        _dump(scan_project(args.project))
        return 0
    if args.cmd == "plan":
        plan = generate_plan(
            args.project,
            args.goal,
            mode=args.mode,
            planner_mode=args.planner_mode,
            budget_cap=args.budget_cap,
            max_parallel=args.max_parallel,
            prefer_executable_agents=args.prefer_executable_agents,
        )
        save_plan_artifact(args.project, plan)
        if args.mode == "auto_execute":
            apply_plan_to_project(args.project, plan, incremental=False)
            exec_res = execute_plan(args.project, plan)
            _dump({"plan": plan, "execution": exec_res})
        else:
            _dump(plan)
        return 0
    if args.cmd == "replan":
        plan = replan_incremental(
            args.project,
            change_type=args.change_type,
            change_description=args.description,
            failed_step_id=args.failed_step,
            mode=args.mode,
            prefer_executable_agents=args.prefer_executable_agents,
        )
        save_plan_artifact(args.project, plan)
        if args.mode == "auto_execute":
            apply_plan_to_project(args.project, plan, incremental=True)
            exec_res = execute_plan(args.project, plan, incremental=True)
            _dump({"plan": plan, "execution": exec_res})
        else:
            _dump(plan)
        return 0
    if args.cmd == "validate":
        doc = json.loads(Path(args.plan_file).read_text(encoding="utf-8-sig"))
        if args.repair:
            fixed, val = repair_plan(doc)
            _dump({"plan": fixed, "validation": val})
            return 0 if val["valid"] else 2
        val = validate_plan(doc)
        _dump(val)
        return 0 if val["valid"] else 2
    if args.cmd == "approve":
        _dump(approve_plan(args.project, execute=args.execute, incremental=args.incremental))
        return 0
    if args.cmd == "execute":
        _dump(execute_plan(args.project, incremental=args.incremental))
        return 0
    if args.cmd == "serve":
        httpd = create_server(args.port)
        print(f"AgentHub Planner API listening on http://127.0.0.1:{httpd.server_address[1]}", file=sys.stderr)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
