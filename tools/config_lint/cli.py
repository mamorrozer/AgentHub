# -*- coding: utf-8 -*-
"""CLI: `lint` and `migrate` (dry-run by default).  Never writes the input."""

from __future__ import annotations

import argparse
import json
import sys

from .lint import lint_file
from .migrate import preview_migration


def main(argv=None):
    parser = argparse.ArgumentParser(prog="config-lint")
    sub = parser.add_subparsers(dest="command", required=True)

    lint = sub.add_parser("lint")
    lint.add_argument("--path", required=True)
    lint.add_argument("--base")
    lint.add_argument("--out")

    migrate = sub.add_parser("migrate")
    migrate.add_argument("--path", required=True)
    migrate.add_argument("--out")
    migrate.add_argument("--apply", action="store_true")
    migrate.add_argument("--rename-stale", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "lint":
        report = lint_file(args.path, base=args.base)
        text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if args.out:
            from pathlib import Path
            Path(args.out).write_text(text, encoding="utf-8")
            print(json.dumps({"valid": report["valid"],
                              "blocked": report["blocked"],
                              "errors": len(report["errors"]),
                              "warnings": len(report["warnings"]),
                              "values_printed": False}, ensure_ascii=False))
        else:
            print(text)
        return 0 if report["dispatch_allowed"] else 2
    if args.apply and not args.out:
        args.out = None
    result = preview_migration(args.path, out=args.out, apply=args.apply,
                               rename_stale=args.rename_stale)
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
