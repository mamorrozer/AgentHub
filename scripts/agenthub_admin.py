# -*- coding: utf-8 -*-
"""Manual budget approver for AgentHub v0.2.0-preview.

This is the only supported approval channel.  It requires a real console
(stdin is a TTY) and the Windows account that owns this installation.  The
Panel HTTP endpoints for approve/grant return 410 and can never reach the
ledger.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT))

from l05 import l05_approval, l05_core, l05_paths  # noqa: E402


def _print(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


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
    _print({"root": l05_core.redact(str(ROOT)),
            "core": l05_core.redact(str(l05_paths.core_dir())),
            "owner": l05_approval.owner_name(),
            "channel": "manual-cli",
            "panel_approval": "REMOVED_410",
            "pending": len(l05_approval.pending_rows())})
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="agenthub-admin")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="show the approval channel").set_defaults(func=cmd_status)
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


if __name__ == "__main__":
    raise SystemExit(main())
