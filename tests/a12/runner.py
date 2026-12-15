"""Run the A12 synthetic acceptance suite and emit a hash-listed evidence bundle.

Usage (from the worktree root):
    python -B -X utf8 -m tests.a12.runner

The runner is offline, never approves tasks and never contacts a provider.
"""

from __future__ import annotations

import subprocess
import sys
import time
import unittest
from pathlib import Path

from .harness import ROOT, ENV_EVIDENCE, evidence_root, finalize_report

TEST_MODULE = "tests.test_a12_cross_layer_acceptance"


def _git_status() -> dict[str, str]:
    try:
        proc = subprocess.run(["git", "status", "--short"], cwd=ROOT, capture_output=True, text=True)
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
        return {"head": head.stdout.strip(), "status": proc.stdout.strip()}
    except OSError as exc:  # pragma: no cover - git is part of the harness
        return {"head": "UNKNOWN", "status": f"ERROR: {exc}"}


def main(argv: list[str] | None = None) -> int:
    del argv
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    root = evidence_root()
    root.mkdir(parents=True, exist_ok=True)
    run_dir = root / f"run-{int(time.time() * 1000)}"
    run_dir.mkdir(parents=True, exist_ok=False)
    import os
    os.environ[ENV_EVIDENCE] = str(run_dir)

    suite = unittest.defaultTestLoader.loadTestsFromName(TEST_MODULE)
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
    report = finalize_report(run_dir, extra={
        "git": _git_status(),
        "unittest": {
            "tests": result.testsRun,
            "failures": len(result.failures),
            "errors": len(result.errors),
            "skipped": len(result.skipped),
            "expected_failures": len(getattr(result, "expectedFailures", [])),
        },
    })
    print(f"\nA12 evidence: {run_dir}")
    print(f"A12 counts: {report['counts']}  unittest: {report['unittest']}")
    return 1 if (result.failures or result.errors) else 0


if __name__ == "__main__":
    raise SystemExit(main())
