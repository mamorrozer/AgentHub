# -*- coding: utf-8 -*-
"""Command line surface (operator + AF04 smoke tests)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import api, detect, fsutil, matrix, migrate, preflight, versions
from .errors import Refusal
from .journal import Journal


def _print(payload, *, as_json: bool, out: str | None) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    if out:
        fsutil.atomic_write_text(out, text + "\n")
    if as_json:
        print(text)
    else:
        if payload.get("ok"):
            print("%s %s" % (payload.get("mode", ""), payload.get("status", "OK")))
        else:
            print("REFUSED %s %s" % (payload.get("code"), payload.get("error")))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ahmig",
                                     description="AF05 AgentHub 数据迁移（v0.3/v0.4.0/v0.4.1 → v0.4.2）")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("--data-root", required=True, help="被迁移的数据根（必填，不做隐式默认）")
        p.add_argument("--app-root", help="目标安装树（含 src/n02/history_migrate.py）")
        p.add_argument("--target", default=versions.TARGET)
        p.add_argument("--snapshot-dir")
        p.add_argument("--snapshot-method", default="auto", choices=["auto", "mirror", "external"])
        p.add_argument("--assume-stopped", action="store_true")
        p.add_argument("--on-failure", default="stop", choices=["stop", "rollback"])
        p.add_argument("--target-build")
        p.add_argument("--json", action="store_true")
        p.add_argument("--out")

    for name in ("inspect", "preflight", "apply", "resume", "verify"):
        common(sub.add_parser(name))
    rb = sub.add_parser("rollback")
    rb.add_argument("--data-root", required=True)
    rb.add_argument("--snapshot-dir")
    rb.add_argument("--expected-snapshot-sha256")
    rb.add_argument("--json", action="store_true")
    rb.add_argument("--out")

    rf = sub.add_parser("refresh")
    rf.add_argument("--data-root", required=True)
    rf.add_argument("--json", action="store_true")
    rf.add_argument("--out")

    rep = sub.add_parser("report")
    rep.add_argument("--data-root", required=True)
    rep.add_argument("--json", action="store_true")
    rep.add_argument("--out")

    mx = sub.add_parser("matrix")
    mx.add_argument("--out")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "matrix":
            payload = matrix.build()
            text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
            if args.out:
                fsutil.atomic_write_text(args.out, text + "\n")
            print(text)
            return 0
        if args.command == "report":
            payload = api.report_documents(args.data_root)
            _print({"ok": True, "mode": "report", **payload}, as_json=args.json, out=args.out)
            return 0
        if args.command == "refresh":
            return _refresh(args)
        if args.command == "rollback":
            payload = api.upgrade({"mode": "rollback", "data_root": args.data_root,
                                   "snapshot_dir": args.snapshot_dir,
                                   "expected_snapshot_sha256": args.expected_snapshot_sha256})
            _print(payload, as_json=args.json, out=args.out)
            return 0 if payload.get("ok") else 3
        request = {
            "mode": args.command, "data_root": args.data_root, "app_root": args.app_root,
            "target": args.target, "snapshot_dir": args.snapshot_dir,
            "snapshot_method": args.snapshot_method,
            "assume_stopped": args.assume_stopped, "on_failure": args.on_failure,
            "target_build": args.target_build,
        }
        payload = api.upgrade(request)
        _print(payload, as_json=args.json, out=args.out)
        if payload.get("ok"):
            return 0
        return 3 if payload.get("code") in ("E_VERIFY_FAILED", "E_BACKUP_TAMPERED") else 2
    except Refusal as exc:
        _print(exc.payload(), as_json=getattr(args, "json", False), out=getattr(args, "out", None))
        return 2


def _refresh(args) -> int:
    root = Path(args.data_root).resolve()
    inv = detect.inventory(root)
    jr = Journal(root)
    ctx = migrate.Context(root, None, jr, root / ".ahmig" / "snapshots", versions.TARGET,
                          options={"migration_id": "af05-refresh"})
    result = migrate.refresh_allowlist(ctx, inv)
    payload = {"ok": True, "mode": "refresh", "root": str(root), **result}
    _print(payload, as_json=args.json, out=args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
