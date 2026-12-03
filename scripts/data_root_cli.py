#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Resolve the AgentHub data root from cmd/PowerShell without guessing."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agenthub_data_root import DataRootRefusal, check_entries, describe, resolve  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="AgentHub data root resolver")
    parser.add_argument("--print", dest="print_root", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--require", action="store_true")
    parser.add_argument("--audit", action="store_true")
    parser.add_argument("--entry", default="cli")
    parser.add_argument("--app-root", default="")
    args = parser.parse_args(argv)
    override = Path(args.app_root) if args.app_root else None
    try:
        if args.audit:
            doc = check_entries()
            print(json.dumps(doc, ensure_ascii=False, indent=2))
            return 0 if doc["ok"] else 9
        if args.json:
            print(json.dumps(describe(args.entry), ensure_ascii=False, indent=2))
            return 0
        root = resolve(args.entry, app_root_override=override)
    except DataRootRefusal as exc:
        print(json.dumps(exc.payload(), ensure_ascii=False), file=sys.stderr)
        return 9
    print(str(root))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
