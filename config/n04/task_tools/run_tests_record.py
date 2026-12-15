#!/usr/bin/env python3
"""Run the real unittest suite and record the outcome without lying about it.

The *step* succeeds because its job is to record a real test run.  Whether the
suite passed is written into ``results/test_outcome.json`` and later used as a
gate by the defect/report/package steps.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="full")
    parser.add_argument("--gate", action="store_true",
                        help="exit non-zero when the suite fails")
    args = parser.parse_args()
    root = Path.cwd()
    out_dir = root / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root) + (os.pathsep + env["PYTHONPATH"]
                                     if env.get("PYTHONPATH") else "")
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    proc = subprocess.run(command, cwd=str(root), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120, env=env)
    log_text = (proc.stdout or "") + ("\n[stderr]\n" + proc.stderr if proc.stderr else "")
    log_path = out_dir / "test_run.log"
    log_path.write_text(log_text, encoding="utf-8", newline="\n")
    ran = 0
    failures = errors = skipped = 0
    match = re.search(r"Ran (\d+) test", log_text)
    if match:
        ran = int(match.group(1))
    for key, target in (("failures", "failures"), ("errors", "errors"),
                        ("skipped", "skipped")):
        found = re.search(r"%s=(\d+)" % key, log_text)
        if found:
            if target == "failures":
                failures = int(found.group(1))
            elif target == "errors":
                errors = int(found.group(1))
            else:
                skipped = int(found.group(1))
    passed = max(0, ran - failures - errors - skipped)
    outcome = {
        "schema": "n04.test-run/1",
        "label": args.label,
        "command": command,
        "cwd": str(root),
        "exit_code": int(proc.returncode),
        "ran": ran,
        "passed": passed,
        "failed": failures,
        "errors": errors,
        "skipped": skipped,
        "log_path": log_path.relative_to(root).as_posix(),
        "log_sha256": sha256_file(log_path),
        "started_at": started,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (out_dir / "test_outcome.json").write_text(
        json.dumps(outcome, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    print(json.dumps({"exit_code": outcome["exit_code"], "ran": ran,
                      "passed": passed, "failed": failures}, ensure_ascii=False))
    return int(proc.returncode) if args.gate else 0


if __name__ == "__main__":
    raise SystemExit(main())
