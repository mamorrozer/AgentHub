#!/usr/bin/env python3
"""R17-D02 F3 raw counterexample: explicit start refusal leaves RESERVED.

Derived from audit/r17_b07/repro_b03_start_blocked_stuck.py at 9d148d9.

Exit 0 means the fixed behavior (released).  Exit 1 prints the counterexample:
the adapter explicitly refused before spawning, yet the reservation remains
RESERVED and lifecycle=UNCERTAIN.

Run against any worktree:
    python -B audit/r17_d02/repro_f3_start_refusal.py --repo <repo-root>
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from harness import DummyBroker  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--out")
    args = ap.parse_args()
    repo = Path(args.repo).resolve()
    sys.path.insert(0, str(repo))
    os.environ.pop("AGENTHUB_DATA_ROOT_MODE", None)
    os.environ.pop("AGENTHUB_TEST_DATA_ROOT", None)
    root = Path(tempfile.mkdtemp(prefix="r17-d02-f3-"))
    data = root / "data"
    data.mkdir()
    os.environ["AGENTHUB_DATA_DIR"] = str(data)
    import agenthub_data_root
    agenthub_data_root.reset_entries()

    from agenthub_workers import host_trust, owner_lease
    from agenthub_workers.storage import sha256_file
    from personal import quota
    from l01 import bridge

    proj = root / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "a.c").write_text("int main(){return 0;}\n", encoding="utf-8")
    backend = "windows-job" if os.name == "nt" else "posix-process-group"
    host_trust.provision_local_owner_trust(
        data, backend=backend, allowed_providers=["antigravity-cli"],
        acknowledgement=host_trust.expected_acknowledgement(backend))
    owner_lease.grant_lease(proj, providers=["antigravity-cli"], hours=8, data_root=data)
    workers = proj / ".agenthub_personal" / "workers"
    workers.mkdir(parents=True)
    (proj / ".agenthub_personal" / "worker_policy.json").write_text(json.dumps({
        "projects": {proj.name: {"enabled": True, "antigravity": {
            "enabled": True, "auth_status": "logged_in",
            "subscription_status": "available",
            "models": ["claude-sonnet-5-5-medium"]}}}}), encoding="utf-8")
    (workers / "antigravity.json").write_text(json.dumps({
        "enabled": True, "real_mode": True, "real_preflight_approved": True,
        "execution_tier": "LOCAL_TRUSTED_OWNER",
        "model": "claude-sonnet-5-5-medium", "timeout_seconds": 180,
        "executable": sys.executable,
        "executable_sha256": sha256_file(sys.executable),
    }), encoding="utf-8")
    quota.grant(str(proj), "antigravity-cli", "execute", 3)

    class FakeAdapter:
        def __init__(self, cfg, run_root_base):
            self.run_root_base = run_root_base

        def _run_root(self, task):
            return self.run_root_base / str(task["run_id"])

        def _state_for(self, task):
            rr = self._run_root(task)
            return SimpleNamespace(get=lambda: {
                "status": "BLOCKED", "stdout_path": str(rr / "stdout.log"),
                "stderr_path": str(rr / "stderr.log")})

        def prepare(self, task):
            rr = self._run_root(task)
            rr.mkdir(parents=True, exist_ok=True)
            (rr / "stdout.log").write_text("", encoding="utf-8")
            (rr / "stderr.log").write_text("", encoding="utf-8")
            return {"status": "PREPARED"}

        def start(self, task):
            return {"status": "BLOCKED", "reason_code": "LAUNCH_BROKER_UNAVAILABLE",
                    "reason_detail": "broker refused before spawning a process"}

    task = {
        "project": str(proj), "task_id": "t-block", "plan_id": "p-block",
        "step_id": "s-block", "run_id": "r-block", "attempt": 1,
        "attempt_id": "att-block-1", "agent": "antigravity",
        "client_id": "antigravity-cli", "model": "claude-sonnet-5-5-medium",
        "role": "execute", "origin": "cli", "operation_kind": "coding",
        "execution_tier": "LOCAL_TRUSTED_OWNER",
        "budget": {"unit": "launches", "max_launches": 1},
        "prompt": "Review", "inputs": ["src/a.c"],
        "expected_artifacts": ["outputs/review_report.md"],
        "timeout_seconds": 240,
    }
    with patch.object(bridge, "_adapter", side_effect=lambda key, cfg, broker_obj, state_root, gate:
                      FakeAdapter(cfg, state_root / "runs")), \
            patch("l01.runtime_probe.valid", return_value=True), \
            patch("agenthub_workers.provider_config.get_provider_override", return_value={}):
        result = bridge.execute_step(dict(task), broker=DummyBroker())
    snap = quota.snapshot(proj)
    bucket = next(b for b in snap["buckets"]
                  if b["client"] == "antigravity-cli" and b["role"] == "execute")
    import sqlite3
    con = sqlite3.connect(proj / ".agenthub_personal" / "state" / "quota.sqlite3")
    reservations = con.execute("SELECT reservation_id,state FROM reservations").fetchall()
    lifecycle = con.execute(
        "SELECT reservation_id,phase,outcome FROM reservation_lifecycle").fetchall()
    con.close()
    evidence = {
        "adapter_start_envelope": "BLOCKED / LAUNCH_BROKER_UNAVAILABLE (explicit refusal)",
        "bridge_status": result["status"],
        "bridge_reason": result["reason_code"],
        "quota_settlement": result.get("quota_settlement"),
        "bucket": {"spent": bucket["spent"], "reserved": bucket["reserved"]},
        "reservations": reservations,
        "lifecycle": lifecycle,
    }
    print(json.dumps(evidence, indent=2, default=str))
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(evidence, indent=2, default=str) + "\n", encoding="utf-8")
    fixed = (
        bucket["reserved"] == 0
        and reservations
        and reservations[-1][1] == "RELEASED"
        and lifecycle
        and lifecycle[-1][1] == "SETTLED"
    )
    if not fixed:
        print("COUNTEREXAMPLE: explicit start refusal left quota RESERVED", file=sys.stderr)
        return 1
    print("FIXED: explicit start refusal released the reservation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())