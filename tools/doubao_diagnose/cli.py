# -*- coding: utf-8 -*-
"""D02 command line."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .classify import diagnose
from .ledger import FaultLedger
from .probe import probe

ROOT = Path(__file__).resolve().parents[2]


def _print(document):
    print(json.dumps(document, ensure_ascii=False, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="doubao_diagnose")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="read-only client probe")
    status.add_argument("--auth-status", action="store_true",
                        help="run `doubao auth status` (login state only)")
    status.add_argument("--acp-evidence", default=str(ROOT / "fixtures" / "doubao_acp_initialize.json"))

    diagnose_parser = sub.add_parser("diagnose", help="classify recorded run facts")
    diagnose_parser.add_argument("--stdout", required=True)
    diagnose_parser.add_argument("--stderr", default=None)
    diagnose_parser.add_argument("--exit-code", type=int, default=None)
    diagnose_parser.add_argument("--timed-out", action="store_true")
    diagnose_parser.add_argument("--expect-artifact", action="append", default=[])
    diagnose_parser.add_argument("--artifact-found", choices=["yes", "no"], default=None)
    diagnose_parser.add_argument("--previous-capabilities", default=None,
                                 help="JSON file with previously granted capabilities")
    diagnose_parser.add_argument("--recovery-verified", action="store_true")
    diagnose_parser.add_argument("--ledger", default=str(ROOT / "evidence" / "fault_ledger.json"))
    diagnose_parser.add_argument("--record", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "status":
        _print(probe(with_auth_status=args.auth_status,
                     acp_evidence=args.acp_evidence))
        return 0

    stdout_path = Path(args.stdout)
    stdout_text = stdout_path.read_text(encoding="utf-8") if stdout_path.is_file() else ""
    stderr_text = (Path(args.stderr).read_text(encoding="utf-8")
                   if args.stderr and Path(args.stderr).is_file() else "")
    previous = None
    if args.previous_capabilities:
        previous = json.loads(Path(args.previous_capabilities).read_text(encoding="utf-8"))
    facts = {
        "stdout": stdout_text,
        "stderr": stderr_text,
        "exit_code": args.exit_code,
        "timed_out": args.timed_out,
        "expected_artifacts": args.expect_artifact,
        "artifact_found": (None if args.artifact_found is None
                           else args.artifact_found == "yes"),
        "previous_capabilities": previous,
        "recovery_verified": args.recovery_verified,
    }
    diagnosis = diagnose(facts)
    ledger = FaultLedger(args.ledger)
    decision = ledger.decision(diagnosis["dedupe_key"],
                               recovery_token=("recovered" if args.recovery_verified else None))
    diagnosis["dispatch_decision"] = decision
    if args.record:
        ledger.record(diagnosis["dedupe_key"], fault=diagnosis["fault"],
                      detail_fingerprint=diagnosis["detail_fingerprint"],
                      recovery_token=("recovered" if args.recovery_verified else None))
    _print(diagnosis)
    return 0 if diagnosis["fault"] in {"OK"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
