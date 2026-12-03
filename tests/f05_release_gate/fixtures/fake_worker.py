#!/usr/bin/env python
"""Deterministic offline fake process for F05 framework self-check.

This is NOT a product test and NOT a model worker. It imports no production
module, opens no network socket, reads no credential, and spawns no subprocess.
It only prints fixed text derived from its scenario argument so that run.py's
argv/log/exit-code/hash capture can be verified end to end.
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path


def emit(scenario: str) -> int:
    print("fake_process=true")
    print("real_model_requests=0")
    print("scenario=" + scenario)
    print("deterministic_digest=" + hashlib.sha256(scenario.encode("utf-8")).hexdigest())
    if scenario == "budget":
        print("BUDGET_OK reservation=1 uncertain_kept=true")
        return 0
    if scenario == "artifact":
        print("ARTIFACT_OK hash_verified=true evidence_bound=true")
        return 0
    if scenario == "fail_control":
        print("DELIBERATE_FAILURE_CONTROL nonzero_exit_expected")
        return 7
    if scenario == "temp_cleanup_blocked":
        # Explicit simulation of a sandbox/PermissionError cleanup block. It is
        # a fixture, not a product failure and not a forged pass.
        print("F05_TMP_DIR=" + str(os.environ.get("F05_TMP_DIR")))
        print("CLEANUP_BLOCKED=true reason=simulated_PermissionError_for_framework_selftest")
        return 0
    if scenario == "temp_cleanup":
        tmp = os.environ.get("F05_TMP_DIR")
        print("F05_TMP_DIR=" + str(tmp))
        if not tmp:
            print("CLEANUP_BLOCKED=true reason=F05_TMP_DIR_not_set")
            return 0
        target = Path(tmp) / "f05_probe.sqlite3"
        target.write_bytes(b"F05 fixture placeholder")
        try:
            target.unlink()
            print("CLEANUP_OK=true")
        except OSError as exc:
            print("CLEANUP_BLOCKED=true reason=%s:%s" % (type(exc).__name__, str(exc)))
        return 0
    print("UNKNOWN_SCENARIO")
    return 2


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: fake_worker.py <budget|artifact|fail_control>")
        return 2
    return emit(argv[0])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
