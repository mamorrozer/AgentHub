# -*- coding: utf-8 -*-
"""命令行走廊：给回归测试和真实回填演练用。

    python -m agenthub_collab_ui state
    python -m agenthub_collab_ui overview [--state=returned] [--project=AE03]
    python -m agenthub_collab_ui check
    python -m agenthub_collab_ui next
    python -m agenthub_collab_ui task --task=M-1
    python -m agenthub_collab_ui evidence --task=AA03
    python -m agenthub_collab_ui prompt --task=M-1 [--no-save] [--confirmed]
    python -m agenthub_collab_ui create --json=spec.json --confirmed
    python -m agenthub_collab_ui import --task=AA03 --file=RESULT.json [--freeze] [--confirmed]

Every command prints one JSON object; exit code 3 when ``ok=false``.
"""
from __future__ import annotations

import argparse
import json
import sys

from . import actions, api


def _emit(doc: dict) -> int:
    print(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if doc.get("ok", True) else 3


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog="agenthub_collab_ui")
    parser.add_argument("command")
    parser.add_argument("--task", default="")
    parser.add_argument("--project", default="")
    parser.add_argument("--state", default="")
    parser.add_argument("--executor", default="")
    parser.add_argument("--priority", default="")
    parser.add_argument("--q", default="")
    parser.add_argument("--file", default="")
    parser.add_argument("--report", default="")
    parser.add_argument("--json", default="")
    parser.add_argument("--delivery-root", default="")
    parser.add_argument("--snapshot-run", default="")
    parser.add_argument("--no-save", action="store_true")
    parser.add_argument("--freeze", action="store_true")
    parser.add_argument("--allow-live", action="store_true")
    parser.add_argument("--confirmed", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.command == "state":
            return _emit(api.state())
        if args.command == "overview":
            return _emit(api.overview({"state": args.state, "project": args.project,
                                      "executor": args.executor,
                                      "priority": args.priority, "q": args.q}))
        if args.command == "check":
            return _emit(api.check_doc())
        if args.command == "next":
            return _emit(api.next_doc())
        if args.command == "task":
            status, doc = api.handle_get("/api/collab/task", {"task_id": args.task,
                                                              "project_id": args.project})
            return _emit(doc)
        if args.command == "evidence":
            status, doc = api.handle_get("/api/collab/evidence",
                                         {"task_id": args.task, "project_id": args.project})
            return _emit(doc)
        if args.command == "prompt":
            return _emit(actions.prompt(args.project, args.task,
                                        save=not args.no_save,
                                        confirmed=args.confirmed))
        if args.command == "create":
            spec = json.loads(open(args.json, "r", encoding="utf-8").read()) \
                if args.json else {}
            spec.setdefault("project_id", args.project)
            spec.setdefault("confirmed", args.confirmed)
            return _emit(actions.create_task(spec))
        if args.command == "import":
            return _emit(actions.import_result({
                "project_id": args.project, "task_id": args.task,
                "source_path": args.file, "report_path": args.report,
                "delivery_root": args.delivery_root, "snapshot_run": args.snapshot_run,
                "freeze": args.freeze, "allow_live": args.allow_live,
                "confirmed": args.confirmed}))
        if args.command == "annotate":
            return _emit(actions.annotate({
                "project_id": args.project, "task_id": args.task,
                "kind": args.state or "close", "reason": args.q or "",
                "path": args.file, "reviewer": args.executor or "",
                "verdict": args.priority or "", "confirmed": args.confirmed}))
        raise SystemExit("未知命令：%s" % args.command)
    except actions.Refused as exc:
        return _emit({"ok": False, "code": exc.code, "error": exc.message,
                      "detail": exc.detail})
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return _emit({"ok": False, "error": {"type": type(exc).__name__,
                                             "message": str(exc)}})


if __name__ == "__main__":
    raise SystemExit(main())
