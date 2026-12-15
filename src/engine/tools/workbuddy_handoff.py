"""CLI for explicit synthetic-only WorkBuddy file transport."""
import argparse
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters.workbuddy_manual import prepare_handoff, import_handoff, mark_uncertain, reconcile_handoff


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    create = subs.add_parser("prepare")
    create.add_argument("root")
    create.add_argument("--identity", required=True, help="JSON file containing the complete identity tuple")
    create.add_argument("--prompt", required=True, help="UTF-8 prompt file")
    create.add_argument("--input", action="append", default=[])
    collect = subs.add_parser("import")
    collect.add_argument("root")
    collect.add_argument("--request-sha256", required=True)
    for name in ("uncertain", "reconcile"):
        item = subs.add_parser(name)
        item.add_argument("root")
        item.add_argument("--actor", required=True)
        item.add_argument("--note", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            result = prepare_handoff(args.root, json.loads(Path(args.identity).read_text(encoding="utf-8")),
                                     prompt=Path(args.prompt).read_text(encoding="utf-8"), inputs=args.input)
        elif args.command == "import":
            result = import_handoff(args.root, request_sha256=args.request_sha256)
        elif args.command == "uncertain":
            mark_uncertain(args.root, actor=args.actor, reason=args.note)
            result = {"status": "UNCERTAIN", "automatic_replay": False}
        else:
            reconcile_handoff(args.root, actor=args.actor, note=args.note)
            result = {"status": "MANUAL_RECONCILED", "new_model_launch_authorized": False}
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except (ValueError, OSError, KeyError) as exc:
        print(json.dumps({"status": "BLOCKED", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
