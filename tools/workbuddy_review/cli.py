# -*- coding: utf-8 -*-
"""D01 command line: read-only status, offline classification, approved verify."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from .discovery import discover
from .gate import evaluate

ROOT = Path(__file__).resolve().parents[2]


def _write(document, name):
    out = ROOT / "evidence" / name
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    return out


def _print(document):
    print(json.dumps(document, ensure_ascii=False, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="workbuddy_review")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="read-only discovery + current verdict")
    status.add_argument("--write-evidence", action="store_true")

    classify = sub.add_parser("classify", help="classify a recorded stream-json file")
    classify.add_argument("--file", required=True)
    classify.add_argument("--expect-artifact")
    classify.add_argument("--artifact")
    classify.add_argument("--expected-model")
    classify.add_argument("--real-run", action="store_true",
                          help="mark the transcript as produced by an approved real run")

    verify = sub.add_parser("verify", help="single approved real run -> gate verdict")
    verify.add_argument("--file", required=True)
    verify.add_argument("--artifact", required=True)
    verify.add_argument("--expect-artifact", required=True)
    verify.add_argument("--expected-model")
    verify.add_argument("--i-approve-real-workbuddy-run", action="store_true")

    args = parser.parse_args(argv)

    if args.command == "status":
        found = discover()
        verdict = evaluate(found)
        document = {"discovery": found, "verdict": verdict,
                    "at": datetime.now(timezone.utc).isoformat()}
        if args.write_evidence:
            document["written_to"] = str(_write(document, "workbuddy_status.json"))
        _print(document)
        return 0

    if args.command == "verify" and not args.i_approve_real_workbuddy_run:
        print("refused: a real client run needs explicit approval; "
              "no request was sent and no quota was used", file=sys.stderr)
        return 2

    text = Path(args.file).read_text(encoding="utf-8")
    verdict = evaluate(discover(), text,
                       expected_model=getattr(args, "expected_model", None),
                       artifact=getattr(args, "artifact", None),
                       artifact_expected=getattr(args, "expect_artifact", None),
                       real_run=bool(getattr(args, "real_run", False)))
    _print(verdict)
    return 0 if verdict["status"] == "AVAILABLE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
