# -*- coding: utf-8 -*-
"""D03 command line: validate a project config and select a client."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .config import load_config, validate_config
from .policy import PROFILES, select


def _print(document):
    print(json.dumps(document, ensure_ascii=False, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="client_switch")
    sub = parser.add_subparsers(dest="command", required=True)

    validate = sub.add_parser("validate")
    validate.add_argument("--config", required=True)

    choose = sub.add_parser("select")
    choose.add_argument("--config", required=True)
    choose.add_argument("--task", default=None,
                        help="JSON task fixture; defaults to a code_write profile")
    choose.add_argument("--profile", choices=sorted(PROFILES), default="code_write")
    choose.add_argument("--requires", default=None,
                        help="comma-separated capability list")
    choose.add_argument("--allow-degraded", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "validate":
        document, validation = load_config(args.config)
        _print({"config": str(args.config), "validation": validation})
        return 0 if validation["valid"] else 1

    config, validation = load_config(args.config)
    if args.task:
        task = json.loads(Path(args.task).read_text(encoding="utf-8"))
    else:
        task = {"profile": args.profile}
        if args.requires:
            task["requires"] = [item.strip() for item in args.requires.split(",")
                                if item.strip()]
        if args.allow_degraded:
            task["allow_degraded"] = True
    decision = select(config, task, validation=validation)
    _print(decision)
    return 0 if decision["mode"] in {"AUTO", "LOCAL"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
