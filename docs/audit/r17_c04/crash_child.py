# -*- coding: utf-8 -*-
"""Child process for the C04 crash test: consume the claim, then die hard.

This file is intentionally outside unittest so ``os._exit(77)`` cannot be
swallowed by a test runner.  The parent verifies that the durable claim created
before ``run_task`` still closes the gate after the crash.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> int:
    repo = Path(sys.argv[1]).resolve()
    base = Path(sys.argv[2]).resolve()
    client = next((p for p in (repo / "client_integration",
                               repo / "adapters" / "client_integration") if p.is_dir()),
                  repo / "client_integration")
    for path in (str(repo), str(repo / "src"),
                 str(client / "src"), str(client / "tests")):
        if path not in sys.path:
            sys.path.insert(0, path)
    for name in ("AGENTHUB_DATA_ROOT_MODE", "AGENTHUB_TEST_DATA_ROOT", "AGENTHUB_DATA_DIR"):
        os.environ.pop(name, None)

    from agenthub_workers.adapters.workbuddy_cn_canary import (
        CANARY_A_KIND, provision_canary_sandbox, run_workbuddy_cn_canary)
    from agenthub_workers.storage import sha256_file
    from test_client_integration import FixtureBroker
    import client_integration.pipeline as pipeline

    data = base / "data"
    work = base / "work"
    prov = provision_canary_sandbox(
        data_root=data, work_dir=work, model="hy4flash", canary_kind=CANARY_A_KIND)
    script = base / "crash_cli.py"
    script.write_text("print('this process must never start')\n", encoding="utf-8")
    bridge = FixtureBroker(root=base / "bridge", state_root=base / "state")

    def crash(*args, **kwargs):
        os._exit(77)  # no finally, no atexit, no revocation

    pipeline.run_task = crash
    run_workbuddy_cn_canary(
        canary_kind=CANARY_A_KIND,
        model="hy4flash",
        broker=bridge,
        state_root=base / "adapter_state",
        adapter_config={
            "executable": sys.executable,
            "executable_sha256": sha256_file(sys.executable),
            "argv_prefix": [str(script)],
        },
        project_root=work,
        data_root=data,
        quota_policy_path=prov["quota_policy_path"],
        personal_local_policy_path=prov["personal_local_policy_path"],
        owner_approved=True,
        approval_ref="C04-CRASH",
        dry_run=False,
        test_only=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
