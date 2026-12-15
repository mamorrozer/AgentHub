# -*- coding: utf-8 -*-
"""Operator entry point for the adaptive repair layer.

    python -m adaptive.cli run    --project <dir> --plan-id <id> [--mode agy]
    python -m adaptive.cli status --project <dir> --plan-id <id>
    python -m adaptive.cli resume --project <dir> --plan-id <id> \
        --step-id STEP-03 --attempt-id <att> --run-id <RUN> --started --pid <pid>

Every command prints the JSON report it produced; the exit code is 0 for a
successful finish and 1 for a pause/stop that needs an operator.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow `python adaptive/cli.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adaptive import paths
from adaptive.orchestrator import AdaptiveOrchestrator, resume
from adaptive.policy import RepairPolicy, PolicyError

paths.bootstrap()

OK_STATUSES = ("COMPLETED",)


def _policy(args) -> RepairPolicy:
    return RepairPolicy(
        max_repairs=args.max_repairs,
        max_model_launches=args.max_launches,
        max_wall_seconds=args.max_seconds,
        max_consecutive_same_signature=args.max_repeats,
        require_regression=not args.no_regression,
        allow_add_regression_tests=not args.no_new_tests,
        repair_timeout_seconds=args.repair_timeout,
        test_timeout_seconds=args.test_timeout,
        project_concurrency=args.project_concurrency,
        model_concurrency=args.model_concurrency,
        priority=args.priority)


def _script(args) -> dict:
    """Fixture script for --mode scripted/crash (empty means 'no script')."""
    if getattr(args, "script", None):
        return json.loads(Path(args.script).read_text(encoding="utf-8"))
    return {}


def _emit(report: dict, as_json: bool) -> int:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("%s  %s" % (report.get("plan_id"), report.get("final_status")))
        print("  reason   : %s" % report.get("stop_reason"))
        print("  rounds   : %d" % len(report.get("rounds") or []))
        print("  budget   : used=%s reserved=%s total=%s" % (
            report["budget"]["used"], report["budget"]["reserved"],
            report["budget"]["total_launches"]))
        print("  evidence : %s" % report.get("evidence_dir"))
        if report.get("detail"):
            print("  detail   : %s" % json.dumps(report["detail"], ensure_ascii=False)[:800])
    return 0 if report.get("final_status") in OK_STATUSES else 1


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(prog="adaptive", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def common(target):
        target.add_argument("--project", required=True, type=Path)
        target.add_argument("--plan-id", required=True)
        target.add_argument("--state-root", type=Path, default=None,
                            help="defaults to <project>/.adaptive")
        target.add_argument("--json", action="store_true")

    run = sub.add_parser("run", help="diagnose, repair, verify and regress")
    common(run)
    run.add_argument("--mode", choices=("agy", "scripted", "crash"), default="agy",
                    help="agy = real model launch (default); scripted = fixture script")
    run.add_argument("--script", type=Path, default=None,
                    help="fixture script JSON for --mode scripted/crash")
    run.add_argument("--model", default=None)
    run.add_argument("--max-repairs", type=int, default=3)
    run.add_argument("--max-launches", type=int, default=6)
    run.add_argument("--max-seconds", type=int, default=900)
    run.add_argument("--max-repeats", type=int, default=2)
    run.add_argument("--repair-timeout", type=int, default=300)
    run.add_argument("--test-timeout", type=int, default=180)
    run.add_argument("--project-concurrency", type=int, default=1)
    run.add_argument("--model-concurrency", type=int, default=1)
    run.add_argument("--priority", type=int, default=5)
    run.add_argument("--no-regression", action="store_true")
    run.add_argument("--no-new-tests", action="store_true")

    status = sub.add_parser("status", help="read the persisted plan state")
    common(status)

    resume_cmd = sub.add_parser("resume", help="reconcile an UNCERTAIN launch, then continue")
    common(resume_cmd)
    resume_cmd.add_argument("--step-id", required=True)
    resume_cmd.add_argument("--attempt-id", required=True)
    resume_cmd.add_argument("--run-id", required=True)
    resume_cmd.add_argument("--started", action="store_true",
                            help="operator attests that the process really started")
    resume_cmd.add_argument("--pid", type=int, default=None)
    resume_cmd.add_argument("--by", default="operator")
    resume_cmd.add_argument("--reason", default="reconcile uncertain launch")
    resume_cmd.add_argument("--evidence", default=None)
    resume_cmd.add_argument("--mode", choices=("agy", "scripted", "crash"), default="agy")
    resume_cmd.add_argument("--script", type=Path, default=None,
                            help="fixture script JSON for --mode scripted/crash")
    resume_cmd.add_argument("--model", default=None)
    resume_cmd.add_argument("--max-repairs", type=int, default=3)
    resume_cmd.add_argument("--max-launches", type=int, default=6)
    resume_cmd.add_argument("--max-seconds", type=int, default=900)
    resume_cmd.add_argument("--max-repeats", type=int, default=2)
    resume_cmd.add_argument("--repair-timeout", type=int, default=300)
    resume_cmd.add_argument("--test-timeout", type=int, default=180)
    resume_cmd.add_argument("--project-concurrency", type=int, default=1)
    resume_cmd.add_argument("--model-concurrency", type=int, default=1)
    resume_cmd.add_argument("--priority", type=int, default=5)
    resume_cmd.add_argument("--no-regression", action="store_true")
    resume_cmd.add_argument("--no-new-tests", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "status":
        policy = RepairPolicy()
    else:
        try:
            policy = _policy(args)
        except PolicyError as exc:
            print("policy error: %s" % exc, file=sys.stderr)
            return 2

    if args.command == "status":
        orchestrator = AdaptiveOrchestrator(
            args.project.expanduser().resolve(), args.plan_id, policy=policy,
            state_root=args.state_root)
        plan = orchestrator.store.plan()
        if plan is None:
            print("no plan %s under %s" % (args.plan_id, orchestrator.store.root),
                  file=sys.stderr)
            return 1
        payload = {"plan_id": args.plan_id, "status": plan["status"],
                   "budget": orchestrator.store.budget(),
                   "budget_invariants": orchestrator.store.budget_invariants(),
                   "steps": [{"step_id": row["step_id"], "status": row["status"],
                              "task_type": row["task_type"],
                              "launches_used": row["launches_used"],
                              "error_code": row["error_code"]}
                             for row in orchestrator.store.steps()],
                   "events": [{"ts": event["ts"], "event": event["event"]}
                              for event in orchestrator.store.events()]}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if args.command == "resume":
        report = resume(
            args.project, args.plan_id,
            disposition={"step_id": args.step_id, "attempt_id": args.attempt_id,
                         "run_id": args.run_id, "started": bool(args.started),
                         "pid": args.pid},
            policy=policy, repair_mode=args.mode, model=args.model,
            repair_script=_script(args), state_root=args.state_root, by=args.by,
            reason=args.reason, evidence=args.evidence)
        return _emit(report, args.json)

    orchestrator = AdaptiveOrchestrator(
        args.project, args.plan_id, policy=policy, repair_mode=args.mode,
        model=args.model, repair_script=_script(args), state_root=args.state_root)
    return _emit(orchestrator.run(), args.json)


if __name__ == "__main__":
    raise SystemExit(main())

