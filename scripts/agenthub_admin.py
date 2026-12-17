# -*- coding: utf-8 -*-
"""Unified local administration entry for AgentHub v0.3.0-dev.

This is the only supported console for actions that must not be reachable from
HTTP: budget approvals, task-draft approval, task execution, reconciliation and
targeted workflow repair.  The Panel endpoints for those actions stay 410.

Command groups (all routed to the same program root and data root):

    status                      unified facts (version, data root, counts)
    budget-list/approve/reject  v0.2.0 budget approval channel (unchanged)
    task-*                      N02 controlled task bridge
    client-*                    N03 client onboarding wizard
    workflow-*                  N04 engineering workflows
    cost-*                      N05 low-cost policy / panel
    runtime-*                   N01 runtime doctor / version / switch
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (str(ROOT), str(ROOT / "src"), str(ROOT / "src" / "app"), str(ROOT / "app")):
    if extra not in sys.path:
        sys.path.insert(0, extra)

from l05 import l05_approval  # noqa: E402
from agenthub_data_root import DataRootRefusal  # noqa: E402


def _print(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _data_root() -> Path:
    """Single authority (W06): no historical fallback, no implicit directory."""
    import sys as _sys
    _root = Path(__file__).resolve().parents[1]
    if str(_root) not in _sys.path:
        _sys.path.insert(0, str(_root))
    from agenthub_data_root import resolve
    return resolve("cli", app_root_override=_root)


def cmd_list(_args) -> int:
    _print(l05_approval.list_requests())
    return 0


def cmd_approve(args) -> int:
    rows = l05_approval.pending_rows()
    item = next((row for row in rows if row.get("id") == args.request_id), None)
    if item is None:
        print("没有这个 pending 申请: %s" % args.request_id, file=sys.stderr)
        return 2
    print("")
    print("AgentHub 预算人工审批")
    print("  请求号   : %s" % item["id"])
    print("  项目     : %s" % item["project"])
    print("  客户端   : %s / %s" % (item["client"], item["role"]))
    print("  申请额度 : %s 次" % item["amount"])
    print("  申请人   : %s" % item.get("requested_by"))
    print("  过期时间 : %s" % item.get("expires_at"))
    print("  审批账户 : %s" % l05_approval.owner_name())
    print("")
    print("确认短语: %s" % item.get("confirm_phrase"))
    try:
        typed = input("逐字输入上面的确认短语（直接回车取消）> ")
    except (EOFError, KeyboardInterrupt):
        print("\n已取消。")
        return 1
    if not typed.strip():
        print("已取消。")
        return 1
    result = l05_approval.approve_cli(args.request_id, typed)
    _print(result)
    return 0 if result.get("ok") else 3


def cmd_reject(args) -> int:
    result = l05_approval.reject_cli(args.request_id, args.reason)
    _print(result)
    return 0


def cmd_status(_args) -> int:
    runtime = {"status": "unavailable", "detail": "agenthub_runtime missing"}
    try:
        from agenthub_runtime import handshake, version
        doc = version.load_manifest(ROOT)
        hello = handshake.hello("panel")
        runtime = {"status": hello.get("status"), "version": doc.get("version"),
                   "channel": doc.get("channel"), "build_id": doc.get("build_id"),
                   "baseline_id": doc.get("baseline_id"),
                   "source_digest": doc.get("source_digest"),
                   "issues": [i.get("code") for i in hello.get("issues") or []]}
    except Exception as exc:  # noqa: BLE001
        runtime = {"status": "error", "detail": "%s: %s" % (type(exc).__name__, exc)}
    try:
        from l05 import l05_v030  # noqa: WPS433
        tasks = l05_v030.tasks_block()
        workflows = l05_v030.workflows_block()
        clients = l05_v030.clients_block()
        clients = {"state": clients.get("state"),
                   "installed": (clients.get("summary") or {}).get("installed"),
                   "cli_usable": (clients.get("summary") or {}).get("cli_usable"),
                   "errors": (clients.get("summary") or {}).get("errors")}
    except Exception as exc:  # noqa: BLE001
        tasks = {"state": "error", "detail": str(exc)}
        workflows = {"state": "error", "detail": str(exc)}
        clients = {"state": "error", "detail": str(exc)}
    tasks_brief = {k: tasks.get(k) for k in
                   ("state", "counts", "drafts", "workflow_enabled")}
    _print({"root": str(ROOT), "data_root": str(_data_root()),
            "owner": l05_approval.owner_name(), "channel": "manual-cli",
            "panel_approval": "REMOVED_410",
            "budget_pending": len(l05_approval.pending_rows()),
            "runtime": runtime, "tasks": tasks_brief,
            "workflows": {k: workflows.get(k) for k in
                          ("state", "batch_count", "task_count", "root")},
            "clients": clients})
    return 0


def _as_code(result) -> int:
    """Sub-CLIs may print and return None; the admin entry always returns an int."""
    return 0 if result is None else int(result)


def _router(argv: list[str]) -> int:
    """Route N-series prefixes before argparse, keeping one entry point."""
    if not argv:
        return cmd_status(None)
    first = argv[0]
    rest = argv[1:]
    if first.startswith("task-"):
        from n02 import cli as n02cli  # noqa: WPS433
        return _as_code(n02cli.main(argv))
    if first.startswith("client-"):
        from agenthub_n03 import cli as n03cli  # noqa: WPS433
        return _as_code(n03cli.main([first[len("client-"):]] + rest))
    if first.startswith("workflow-"):
        from n04_workflows import cli as n04cli  # noqa: WPS433
        return _as_code(n04cli.main([first[len("workflow-"):]] + rest))
    if first == "workflow":
        from n04_workflows import cli as n04cli  # noqa: WPS433
        return _as_code(n04cli.main(rest))
    if first.startswith("cost-"):
        from agenthub_cost import cli as costcli  # noqa: WPS433
        return _as_code(costcli.main([first[len("cost-"):]] + rest))
    if first == "cost":
        from agenthub_cost import cli as costcli  # noqa: WPS433
        return _as_code(costcli.main(rest))
    if first.startswith("runtime-"):
        from agenthub_runtime import cli as rtcli  # noqa: WPS433
        alias = {"runtime-doctor": "doctor", "runtime-version": "version",
                 "runtime-bindings": "bindings", "runtime-digest": "digest"}.get(first)
        return _as_code(rtcli.main([alias or first[len("runtime-"):]] + rest))
    if first == "runtime":
        from agenthub_runtime import cli as rtcli  # noqa: WPS433
        return _as_code(rtcli.main(rest))
    return -1


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    routed = _router(argv)
    if routed >= 0:
        return routed
    parser = argparse.ArgumentParser(prog="agenthub-admin")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="show unified version/data/task facts").set_defaults(
        func=cmd_status)
    sub.add_parser("budget-list", help="list pending requests").set_defaults(func=cmd_list)
    p = sub.add_parser("budget-approve", help="approve one request in a real console")
    p.add_argument("request_id")
    p.set_defaults(func=cmd_approve)
    p = sub.add_parser("budget-reject", help="reject one request in a real console")
    p.add_argument("request_id")
    p.add_argument("--reason", default="owner rejected")
    p.set_defaults(func=cmd_reject)
    args = parser.parse_args(argv)
    return args.func(args)


def safe_main(argv=None) -> int:
    """AD01 fix: a data-root refusal is one JSON line, never a traceback.

    The launcher resolves the data root early when nothing is declared, but when
    AGENTHUB_DATA_DIR is set and the config disagrees the refusal is raised here.
    Exit 9 with the stable code matches scripts/data_root_cli.py.
    """
    try:
        return main(argv)
    except DataRootRefusal as exc:
        print(json.dumps(exc.payload(), ensure_ascii=False), file=sys.stderr)
        return 9


if __name__ == "__main__":
    raise SystemExit(safe_main())
