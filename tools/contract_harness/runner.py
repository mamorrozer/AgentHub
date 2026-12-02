# -*- coding: utf-8 -*-
"""Corpus runner: invoke the real parser for each case and compare.

Two modes:
* ``--freeze`` prints observed results (used once to snapshot expectations);
* default compares each case with ``expected`` in the manifest and enforces
  ``must_fail`` for corrupt/blocked inputs.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKER = HERE / "worker.py"
ROOT = HERE.parents[1]


def run_case(case, fixtures, timeout=30):
    fixture = fixtures / case["file"]
    if not fixture.is_file():
        return {"ok": False, "reason_code": "FIXTURE_MISSING",
                "detail": str(fixture)}
    command = [sys.executable, str(WORKER), "--client", case["client"],
               "--fixture", str(fixture),
               "--args-json", json.dumps(case.get("args") or {}, ensure_ascii=False)]
    try:
        proc = subprocess.run(command, capture_output=True, text=True,
                              errors="replace", timeout=timeout)
    except subprocess.SubprocessError as exc:
        return {"ok": False, "reason_code": "WORKER_TIMEOUT",
                "detail": type(exc).__name__}
    if proc.returncode != 0:
        return {"ok": False, "reason_code": "WORKER_FAILED",
                "detail": (proc.stderr or "")[-400:]}
    try:
        return json.loads((proc.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "reason_code": "WORKER_BAD_OUTPUT",
                "detail": (proc.stdout or "")[-200:]}


def execute(manifest, fixtures):
    cases = manifest.get("cases") or []
    rows = []
    for case in cases:
        actual = run_case(case, fixtures)
        expected = case.get("expected") or {}
        checks = {
            "ok": actual.get("ok") is expected.get("ok"),
            "reason_code": actual.get("reason_code") == expected.get("reason_code"),
        } if expected else {"ok": None, "reason_code": None}
        must_fail_ok = (not case.get("must_fail")) or (actual.get("ok") is False)
        passed = (expected.get("ok") is actual.get("ok")
                  and expected.get("reason_code") == actual.get("reason_code")
                  and must_fail_ok) if expected else None
        rows.append({
            "client": case["client"], "case": case["case"],
            "origin": case.get("origin"), "must_fail": bool(case.get("must_fail")),
            "expected": expected, "actual": actual,
            "checks": checks, "must_fail_ok": bool(must_fail_ok),
            "pass": passed,
        })
    summary = {
        "total": len(rows),
        "passed": sum(1 for row in rows if row["pass"] is True),
        "failed": sum(1 for row in rows if row["pass"] is False),
        "not_frozen": sum(1 for row in rows if row["pass"] is None),
        "must_fail_violations": sum(1 for row in rows if not row["must_fail_ok"]),
        "by_client": {client: sum(1 for row in rows if row["client"] == client)
                      for client in sorted({row["client"] for row in rows})},
    }
    return {
        "schema": "agenthub.contract-corpus.report/1",
        "at": datetime.now(timezone.utc).isoformat(),
        "manifest": manifest.get("generated_at"),
        "summary": summary,
        "rows": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", default=str(ROOT / "fixtures" / "manifest.json"))
    parser.add_argument("--fixtures", default=str(ROOT / "fixtures"))
    parser.add_argument("--out", default=None)
    parser.add_argument("--freeze", action="store_true")
    args = parser.parse_args(argv)
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    report = execute(manifest, Path(args.fixtures))
    if args.freeze:
        observed = {("%s/%s" % (row["client"], row["case"])): row["actual"]
                    for row in report["rows"]}
        payload = {"schema": "agenthub.contract-corpus.observed/1",
                   "at": report["at"], "observed": observed,
                   "report": report}
    else:
        payload = report
    if args.out:
        Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                                  encoding="utf-8")
    print(json.dumps(payload.get("summary", {}), ensure_ascii=False, indent=2))
    if args.freeze:
        return 0
    summary = report["summary"]
    return 0 if summary["failed"] == 0 and summary["not_frozen"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
