# -*- coding: utf-8 -*-
"""Local CLI for the task centre (read + draft generation only).

    python -m agenthub_task_center list [--state failed] [--project X]
    python -m agenthub_task_center show --task N02-...
    python -m agenthub_task_center form
    python -m agenthub_task_center report --scope concise|full|index
    python -m agenthub_task_center handoff [--task N02-...]
    python -m agenthub_task_center cancel --task N02-... --reason "..."
    python -m agenthub_task_center doctor

No sub-command approves, runs, repairs, reconciles or grants.  Those stay in
``agenthub-admin.cmd`` on a real console.
"""
from __future__ import annotations

import argparse
import json
import sys

from . import VERSION, actions, config as cfg, drafts, handoff, identity, model, reports


def _print(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def _config(args) -> cfg.TaskCentreConfig:
    return cfg.load(args.config or None, args.home or None)


def cmd_list(args, config) -> int:
    collection = model.collect(config, state=args.state, project=args.project,
                               client=args.client, source=args.source, q=args.q)
    rows = [{"task_id": t["task_id"], "source": t["source"], "state": t["state"],
             "group": t["state_group"], "template": t["template"],
             "project": t["project_id"], "priority": t["priority"],
             "artifact_count": t.get("artifact_count"),
             "artifact_present_count": t.get("artifact_present_count"),
             "artifact_missing_count": t.get("artifact_missing_count"),
             "dag": "%d/%d" % (t["dag"]["done"], t["dag"]["total"])}
            for t in collection["tasks"]]
    if args.json:
        _print({"counts": collection["counts"], "tasks": rows})
        return 0
    print("%-38s %-11s %-9s %-8s %-22s %s"
          % ("TASK", "STATE", "GROUP", "DAG", "PROJECT", "TEMPLATE"))
    for row in rows:
        print("%-38s %-11s %-9s %-8s %-22s %s"
              % (row["task_id"][:38], row["state"], row["group"], row["dag"],
                 row["project"][:22], row["template"]))
    print("\ncounts: %s" % json.dumps(collection["counts"], ensure_ascii=False,
                                      sort_keys=True))
    return 0


def cmd_show(args, config) -> int:
    collection = model.collect(config, source=args.source or None, verify_artifacts=True)
    task = model.find(collection, args.source or (config.sources[0].id if config.sources else ""),
                      args.task)
    if not task:
        task = next((t for t in collection["tasks"] if t["task_id"] == args.task), None)
    if not task:
        print("NOT_FOUND: %s" % args.task, file=sys.stderr)
        return 1
    if args.json:
        _print(task)
        return 0
    print("%s  %s  (%s)" % (task["task_id"], task["state_label"], task["template"]))
    print("goal: %s" % task["goal"])
    print("approval: %s -> %s" % ((task["approval"] or {}).get("state"),
                                 (task["approval"] or {}).get("command")))
    print("dag: %d/%d" % (task["dag"]["done"], task["dag"]["total"]))
    print(reports.artifact_line(task))
    print(reports.version_line(task))
    for step in task["dag"]["steps"]:
        print("  - %-14s %-10s %-10s %s" % (step["step_id"], step["agent"],
                                           step["status"], step["reason_code"]))
    if task.get("failure"):
        print("failure: %s" % task["failure"]["code"])
        print("advice: %s" % task["failure"]["suggestion"])
    return 0


def cmd_form(args, config) -> int:
    _print(drafts.options(config))
    return 0


def cmd_report(args, config) -> int:
    collection = model.collect(config, source=getattr(args, "source", None) or None,
                               verify_artifacts=True)
    if args.save:
        result = reports.write(config, collection, args.scope)
        _print(result)
        return 0
    print(reports.render(config, collection, args.scope)["text"])
    return 0


def cmd_handoff(args, config) -> int:
    collection = model.collect(config, source=args.source or None)
    doc = handoff.write(config, collection, task_id=args.task or "",
                        source=args.source or "") if args.save else \
        handoff.build(config, collection, task_id=args.task or "", source=args.source or "")
    if args.save:
        _print({"path": doc["path"], "bytes": doc.get("bytes"),
                "task_count": doc.get("task_count")})
    else:
        print(doc["text"])
    return 0


def cmd_cancel(args, config) -> int:
    source = config.source(args.source or "")
    if source is None:
        print("SOURCE_UNKNOWN: %s" % args.source, file=sys.stderr)
        return 2
    _print(actions.cancel_request(config, source, args.task, args.reason))
    return 0


def cmd_doctor(args, config) -> int:
    checks = []
    checks.append({"check": "config", "ok": config.path.is_file(),
                   "detail": str(config.path)})
    for source in config.sources:
        ledger_ok = bool(source.ledger and source.ledger.is_file())
        mode = ""
        if ledger_ok:
            try:
                from . import n02_ledger
                con, mode = n02_ledger._connect(source.ledger)
                con.close()
            except Exception as exc:  # noqa: BLE001
                mode = "error: %s" % exc
        checks.append({"check": "source:%s" % source.id, "ok": ledger_ok,
                       "state": source.state, "ledger": str(source.ledger),
                       "open": mode, "detail": source.detail})
        checks.append({"check": "inbox:%s" % source.id,
                       "ok": bool(source.inbox and source.inbox.is_dir()),
                       "path": str(source.inbox)})
    checks.append({"check": "templates",
                   "ok": True,
                   "source": "n04-workflows" if (config.templates_dir
                                                 and config.templates_dir.is_dir())
                   else "mirror"})
    checks.append({"check": "write_isolation", "ok": True,
                   "detail": "只写 reports/plans/requests/staged + N02 草稿箱",
                   "roots": [str(config.reports_dir), str(config.plans_dir),
                             str(config.requests_dir), str(config.staged_dir)]})
    forbidden = sorted(actions.__dict__.keys())
    checks.append({"check": "no_authorisation_helpers",
                   "ok": not any(name.startswith(("approve", "run_", "repair"))
                                 for name in forbidden),
                   "public": [n for n in forbidden if not n.startswith("_")][:6]})
    ok = all(item["ok"] for item in checks)
    _print({"schema": "agenthub.taskcenter.doctor/1", "ok": ok, "version": VERSION,
            "identity": identity(), "checks": checks})
    return 0 if ok else 1


def parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="task_center.json 路径")
    common.add_argument("--home", help="工作目录（reports/plans/requests 的根）")
    root = argparse.ArgumentParser(prog="agenthub_task_center",
                                  description="AgentHub 任务中心（只读聚合 + 草稿生成）")
    sub = root.add_subparsers(dest="command", required=True)

    p = sub.add_parser("list", parents=[common], help="列出任务")
    p.add_argument("--state", help="pending/approved/running/done/failed/uncertain/remote_draft")
    p.add_argument("--project")
    p.add_argument("--client")
    p.add_argument("--source")
    p.add_argument("--q")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("show", parents=[common], help="单个任务详情")
    p.add_argument("--task", required=True)
    p.add_argument("--source")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("form", parents=[common], help="表单选项（工程/模板/默认值）")
    p.set_defaults(func=cmd_form)

    p = sub.add_parser("report", parents=[common], help="生成报告")
    p.add_argument("--scope", default="concise", choices=["concise", "full", "index"])
    p.add_argument("--source", help="只统计某个来源（n02-main / n02-demo）")
    p.add_argument("--save", action="store_true")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("handoff", parents=[common], help="生成交接文本")
    p.add_argument("--task")
    p.add_argument("--source")
    p.add_argument("--save", action="store_true")
    p.set_defaults(func=cmd_handoff)

    p = sub.add_parser("cancel", parents=[common], help="写取消请求（不改状态）")
    p.add_argument("--task", required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--reason", default="")
    p.set_defaults(func=cmd_cancel)

    p = sub.add_parser("doctor", parents=[common], help="自检")
    p.set_defaults(func=cmd_doctor)
    return root


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        config = _config(args)
    except Exception as exc:  # noqa: BLE001
        print("CONFIG_ERROR: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2
    try:
        return args.func(args, config)
    except Exception as exc:  # noqa: BLE001
        print("%s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
