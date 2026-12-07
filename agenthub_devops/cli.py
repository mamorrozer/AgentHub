# -*- coding: utf-8 -*-
"""S09 command line.

    python -m agenthub_devops.cli init
    python -m agenthub_devops.cli split        --goal G_S09_DEMO
    python -m agenthub_devops.cli prepare      --goal G_S09_DEMO
    python -m agenthub_devops.cli dev-start    --task T_M01
    python -m agenthub_devops.cli patch-create --task T_M01 --patch-id P_M01_v1
    python -m agenthub_devops.cli verify-patch --patch P_M01_v1 --run-tests
    python -m agenthub_devops.cli check        --goal G_S09_DEMO
    python -m agenthub_devops.cli merge-plan   --goal G_S09_DEMO --dry-run
    python -m agenthub_devops.cli merge-commit --goal G_S09_DEMO --integrator integrator-01
    python -m agenthub_devops.cli freeze       --stage development
    python -m agenthub_devops.cli cancel       --task T_M04 --reason "..."
    python -m agenthub_devops.cli repair-draft --task T_M05
    python -m agenthub_devops.cli preflight    --dirs release,demo/synthetic_project
    python -m agenthub_devops.cli finalize     --goal G_S09_DEMO
    python -m agenthub_devops.cli status       --goal G_S09_DEMO
    python -m agenthub_devops.cli ui-export    --goal G_S09_DEMO
    python -m agenthub_devops.cli serve        --goal G_S09_DEMO --port 8765

Every command prints one JSON object; exit code 3 when ``ok=false``.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

def _default_root() -> Path:
    app_root = Path(__file__).resolve().parents[1]
    if str(app_root) not in sys.path:
        sys.path.insert(0, str(app_root))
    from agenthub_data_root import resolve
    return (resolve("devops", app_root_override=app_root) / "devops").resolve()


def _emit(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def _resolve_goal(root: Path, value: str) -> dict:
    from agenthub_devops import split
    candidate = Path(value)
    if candidate.is_file():
        return split.load(root, candidate.stem)
    return split.load(root, Path(value).stem)


def _run_tests(root, task: dict, patch_id: str) -> dict:
    from agenthub_devops import gate, isolation, util
    ws = isolation.workspace_path(root, task)
    log_dir = root / "evidence" / "module_tests"
    log_dir.mkdir(parents=True, exist_ok=True)
    command = [sys.executable] + [part for part in task["test_command"]
                                  if part != "@PYTHON@"]
    result = util.run(command, ws, timeout=int(task.get("test_timeout") or 120))
    log_path = log_dir / ("%s.log" % patch_id)
    util.write_text(log_path, (result.get("stdout") or "") +
                    ("\n--- stderr ---\n" + (result.get("stderr") or "")))
    outcome = gate.parse_outcome(result)
    outcome.update({"log_path": util.to_posix(log_path.relative_to(root)),
                    "log_tail": util.tail(result.get("stdout") or
                                          result.get("stderr"), 12),
                    "command": " ".join(task["test_command"]),
                    "workspace": task["workspace"],
                    "at": util.now()})
    return outcome


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="agenthub-devops")
    parser.add_argument("--root", default=None)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init")
    sub.add_parser("templates")

    p = sub.add_parser("split")
    p.add_argument("--goal", required=True)

    p = sub.add_parser("prepare")
    p.add_argument("--goal", required=True)
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("dev-start")
    p.add_argument("--goal", required=True)
    p.add_argument("--task", required=True)

    p = sub.add_parser("patch-create")
    p.add_argument("--goal", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--patch-id", default="")
    p.add_argument("--author", default="")
    p.add_argument("--message", default="")

    p = sub.add_parser("verify-patch")
    p.add_argument("--goal", required=True)
    p.add_argument("--patch", required=True)
    p.add_argument("--run-tests", action="store_true")

    p = sub.add_parser("check")
    p.add_argument("--goal", required=True)

    p = sub.add_parser("merge-plan")
    p.add_argument("--goal", required=True)
    p.add_argument("--integrator", default="")
    p.add_argument("--no-dry-run", action="store_true")

    p = sub.add_parser("merge-commit")
    p.add_argument("--goal", required=True)
    p.add_argument("--integrator", required=True)
    p.add_argument("--plan", default="")

    p = sub.add_parser("freeze")
    p.add_argument("--stage", required=True)
    p.add_argument("--reason", default="")

    p = sub.add_parser("unfreeze")
    p.add_argument("--stage", required=True)

    p = sub.add_parser("cancel")
    p.add_argument("--goal", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--reason", default="")

    p = sub.add_parser("repair-draft")
    p.add_argument("--goal", required=True)
    p.add_argument("--task", required=True)

    p = sub.add_parser("preflight")
    p.add_argument("--dirs", default="release")
    p.add_argument("--write", action="store_true")

    p = sub.add_parser("finalize")
    p.add_argument("--goal", required=True)
    p.add_argument("--out", default="")
    p.add_argument("--title", default="")

    p = sub.add_parser("status")
    p.add_argument("--goal", required=True)

    p = sub.add_parser("ui-export")
    p.add_argument("--goal", required=True)

    p = sub.add_parser("serve")
    p.add_argument("--goal", required=True)
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="127.0.0.1")

    args = parser.parse_args(argv)
    if args.root:
        root = Path(args.root).resolve()
        app_root = Path(__file__).resolve().parents[1].resolve()
        try:
            root.relative_to(app_root)
            _emit({"ok": False, "error": {"type": "DEVOPS_ROOT_INSIDE_APP",
                                          "message": "S09 数据目录不能位于程序根内：%s" % root}})
            return 3
        except ValueError:
            pass
    else:
        try:
            root = _default_root()
        except Exception as exc:  # noqa: BLE001
            _emit({"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}})
            return 3

    try:
        if args.command == "init":
            from agenthub_devops import lifecycle, patches, util
            for name in ("goals", "drafts", "task_briefs", "dev_workspaces",
                         "patches", "checks", "merge", "release", "state",
                         "preflight", "reports", "ui/data", "evidence", "repair"):
                util.ensure_dir(root / name)
            patches.save_registry(root, patches.load_registry(root))
            util.write_json(root / "state" / "freeze.json",
                            lifecycle.load_freeze(root))
            return _emit({"ok": True, "root": str(root),
                          "layout": ["goals", "drafts", "task_briefs",
                                     "dev_workspaces", "patches", "checks",
                                     "merge", "release", "state", "preflight",
                                     "reports", "ui/data", "evidence", "repair"]})
        if args.command == "templates":
            from agenthub_devops import schema
            return _emit({"ok": True, "goal_schema": schema.SCHEMA_GOAL,
                          "task_schema": schema.SCHEMA_TASK,
                          "stages": ["split", "development", "merge", "release"]})
        if args.command == "split":
            from agenthub_devops import schema, split
            goal_path = Path(args.goal)
            if not goal_path.is_absolute():
                goal_path = root / args.goal if (root / args.goal).is_file() \
                    else root / "goals" / (Path(args.goal).stem + ".json")
            doc = split.split(root, schema.load_goal(goal_path))
            return _emit({"ok": True, "goal_id": doc["goal_id"],
                          "tasks": len(doc["tasks"]), "order": doc["order"],
                          "baseline_digest": doc["baseline_digest"],
                          "draft": "drafts/%s.json" % doc["goal_id"],
                          "briefs": ["task_briefs/%s.md" % row["task_id"]
                                     for row in doc["tasks"]]})
        if args.command == "prepare":
            from agenthub_devops import isolation, util
            document = _resolve_goal(root, args.goal)
            doc = isolation.prepare_all(root, document)
            util.write_json(root / "drafts" /
                            ("%s.prepare.json" % document["goal_id"]), doc)
            return _emit({"ok": True, **doc})
        if args.command == "dev-start":
            from agenthub_devops import isolation, patches, split
            document = _resolve_goal(root, args.goal)
            task = split.task_by_id(document, args.task)
            probe = isolation.verify_workspace(root, task)
            if not probe.get("ok"):
                return _emit({"ok": False, "error": probe})
            snap = patches.capture_before(
                isolation.workspace_path(root, task), task)
            return _emit({"ok": True, "task_id": task["task_id"],
                          "workspace": task["workspace"], "snapshot": snap,
                          "baseline": probe})
        if args.command == "patch-create":
            from agenthub_devops import lifecycle, patches, split
            document = _resolve_goal(root, args.goal)
            task = split.task_by_id(document, args.task)
            lifecycle.assert_not_frozen(root, "development", "patch-create")
            entry = patches.create(root, document, task,
                                   patch_id=args.patch_id, author=args.author,
                                   message=args.message)
            return _emit({"ok": True, "patch_id": entry["patch_id"],
                          "task_id": entry["task_id"],
                          "diff_sha256": entry["diff_sha256"],
                          "files": [row["path"] for row in entry["files"]],
                          "status": entry["status"]})
        if args.command == "verify-patch":
            from agenthub_devops import patches, split
            document = _resolve_goal(root, args.goal)
            probe = patches.verify(root, args.patch)
            outcome = None
            if args.run_tests:
                entry = patches.get(root, args.patch)
                task = split.task_by_id(document, entry["task_id"])
                outcome = _run_tests(root, task, args.patch)
                patches.record_test(root, args.patch, outcome)
            return _emit({"ok": bool(probe.get("ok")) and
                          (outcome is None or outcome.get("status") == "PASS"),
                          "verify": probe, "test": outcome})
        if args.command == "check":
            from agenthub_devops import conflicts
            document = _resolve_goal(root, args.goal)
            doc = conflicts.analyse(root, document)
            return _emit({"ok": True, "errors": doc["errors"],
                          "warnings": doc["warnings"],
                          "kinds": sorted({row["kind"] for row in doc["conflicts"]}),
                          "report": "checks/%s.conflicts.json" % document["goal_id"]})
        if args.command == "merge-plan":
            from agenthub_devops import merge
            document = _resolve_goal(root, args.goal)
            plan = merge.build(root, document, integrator=args.integrator,
                               dry_run=not args.no_dry_run)
            return _emit({"ok": True, "plan_id": plan["plan_id"],
                          "status": plan["status"], "gates": plan["gates"],
                          "tests": plan["tests"],
                          "excluded": [row["task_id"] for row in plan["excluded"]],
                          "plan": "merge/%s.json" % plan["plan_id"]})
        if args.command == "merge-commit":
            from agenthub_devops import merge, util
            document = _resolve_goal(root, args.goal)
            plan_id = args.plan
            if not plan_id:
                pointer = util.read_json(root / "merge" / "current.json", {})
                plan_id = pointer.get("plan_id") or ""
            plan = merge.load(root, plan_id)
            if not plan:
                return _emit({"ok": False,
                              "error": "merge plan not found: %s" % plan_id})
            outcome = merge.commit(root, document, plan, integrator=args.integrator)
            return _emit({"ok": True, **outcome})
        if args.command == "freeze":
            from agenthub_devops import lifecycle
            return _emit({"ok": True, **lifecycle.freeze(root, args.stage,
                                                         reason=args.reason)})
        if args.command == "unfreeze":
            from agenthub_devops import lifecycle
            return _emit({"ok": True, **lifecycle.unfreeze(root, args.stage)})
        if args.command == "cancel":
            from agenthub_devops import lifecycle, split
            document = _resolve_goal(root, args.goal)
            task = split.task_by_id(document, args.task)
            return _emit({"ok": True, **lifecycle.cancel(root, document, task,
                                                         reason=args.reason)})
        if args.command == "repair-draft":
            from agenthub_devops import repair, split
            document = _resolve_goal(root, args.goal)
            doc = repair.draft(root, document, args.task)
            return _emit({"ok": True, "repair_id": doc["repair_id"],
                          "next_patch_id": doc["next_patch_id"],
                          "draft": "repair/%s.md" % doc["repair_id"]})
        if args.command == "preflight":
            from agenthub_devops import preflight
            targets = [item.strip() for item in args.dirs.split(",") if item.strip()]
            doc = preflight.run(root, targets, write=True)
            return _emit({"ok": bool(doc["ok"]), "targets": len(doc["targets"]),
                          "findings": sum(len(row.get("findings") or [])
                                          for row in doc["targets"]),
                          "report": "preflight/preflight_report.json"})
        if args.command == "finalize":
            from agenthub_devops import report
            document = _resolve_goal(root, args.goal)
            out = Path(args.out) if args.out else root
            if not out.is_absolute():
                out = (root / out).resolve()
            written = report.finalize(root, document, out_dir=out,
                                      title=args.title or "")
            return _emit({"ok": True, "status": written["status"], **written})
        if args.command == "status":
            from agenthub_devops import lifecycle, repair
            document = _resolve_goal(root, args.goal)
            status = lifecycle.status(root, document)
            dispatch = repair.dispatch_plan(root, document)
            return _emit({"ok": True, "frozen": status["frozen"],
                          "release_writer": status["release_writer"],
                          "tasks": status["tasks"],
                          "dispatch": {key: dispatch[key] for key in
                                       ("dispatchable", "repairs", "done")}})
        if args.command == "ui-export":
            from agenthub_devops import ui
            document = _resolve_goal(root, args.goal)
            return _emit({"ok": True, **ui.export(root, document)})
        if args.command == "serve":
            from agenthub_devops import ui
            document = _resolve_goal(root, args.goal)
            ui.export(root, document)
            ui.serve(root, document, port=args.port, host=args.host)
            return 0
        raise ValueError("unknown command %r" % args.command)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        _emit({"ok": False, "error": {"type": type(exc).__name__,
                                      "message": str(exc)}})
        return 3


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
