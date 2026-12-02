# -*- coding: utf-8 -*-
"""CLI: storage report, verified copy, verified restore.  Never deletes."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .archive import copy_verify, render_plan, restore_verified, write_manifest
from .report import build_report


def main(argv=None):
    parser = argparse.ArgumentParser(prog="storage-report")
    sub = parser.add_subparsers(dest="command", required=True)

    report = sub.add_parser("report")
    report.add_argument("--root", required=True)
    report.add_argument("--out")
    report.add_argument("--markdown")
    report.add_argument("--max-files", type=int, default=20000)
    report.add_argument("--large-mb", type=int, default=50)
    report.add_argument("--stale-days", type=int, default=30)

    copy = sub.add_parser("copy")
    copy.add_argument("--source", required=True)
    copy.add_argument("--dest-dir", required=True)
    copy.add_argument("--manifest", required=True)

    restore = sub.add_parser("restore")
    restore.add_argument("--manifest", required=True)
    restore.add_argument("--to", required=True)

    args = parser.parse_args(argv)
    if args.command == "report":
        document = build_report(args.root, max_files=args.max_files,
                                large_bytes=args.large_mb * 1024 * 1024,
                                stale_days=args.stale_days)
        text = json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        if args.markdown:
            Path(args.markdown).write_text(render_plan(document), encoding="utf-8")
        if not args.out and not args.markdown:
            print(text)
        else:
            print(json.dumps({"files": document["scan"]["files"],
                              "bytes": document["scan"]["bytes"],
                              "plan": len(document["plan"]),
                              "delete": False}, ensure_ascii=False))
        return 0
    if args.command == "copy":
        record = copy_verify(args.source, args.dest_dir)
        if record.get("verified"):
            write_manifest(record, args.manifest)
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0 if record.get("verified") else 2
    result = restore_verified(args.manifest, args.to)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("restored") else 2


if __name__ == "__main__":
    sys.exit(main())
