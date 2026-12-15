#!/usr/bin/env python3
"""R17-D02 F4 raw counterexample: daily refund disagrees with quota settlement.

Two independent divergences are exercised:

A. L01 says the reservation is already COMMITTED (a zero-token reason is not a
   refund instruction), but the old daily layer refunds on reason alone.
B. The provider reports zero tokens but a positive client-reported cost; the
   old daily layer treats "zero token" as "zero fee".

Both cases must leave the daily debit charged.  Exit 0 = fixed.

Run against any worktree:
    python -B audit/r17_d02/repro_f4_refund_divergence.py --repo <repo-root>
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch


def run_case(repo: Path, label: str, fake_result: dict) -> dict:
    import agenthub_data_root
    agenthub_data_root.reset_entries()
    root = Path(tempfile.mkdtemp(prefix="r17-d02-f4-"))
    data = root / "data"
    data.mkdir()
    os.environ["AGENTHUB_DATA_DIR"] = str(data)
    from agenthub_workers import host_trust, trust_policy
    backend = "windows-job" if os.name == "nt" else "posix-process-group"
    host_trust.provision_local_owner_trust(
        data, backend=backend, allowed_providers=["antigravity-cli"],
        acknowledgement=host_trust.expected_acknowledgement(backend))
    trust_policy.add_trust_root(
        root, providers=["antigravity-cli"],
        auto_allow_models=["claude-sonnet-5-5-medium"], daily_auto_limit=5,
        data_root=data)
    proj = root / "proj"
    proj.mkdir()
    from l01 import bridge
    from agenthub_orchestration import dispatch
    request = {
        "project": str(proj), "client_id": "antigravity-cli",
        "model": "claude-sonnet-5-5-medium", "operation_kind": "coding",
        "inputs": [], "expected_artifacts": ["out.txt"], "attempt_id": "att-" + label,
    }
    with patch.object(bridge, "execute_step", return_value=dict(fake_result)):
        result = dispatch.execute_owner_step(request)
    ledger = trust_policy.daily_budget_path(data)
    used = None
    if ledger.is_file():
        doc = json.loads(ledger.read_text(encoding="utf-8-sig"))
        used = next(iter(doc["roots"].values()))["used"]
    return {
        "case": label,
        "result_status": result.get("status"),
        "daily_used_after": used,
        "daily_billing_disposition": result.get("daily_billing_disposition"),
        "daily_refund": result.get("daily_refund"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--out")
    args = ap.parse_args()
    repo = Path(args.repo).resolve()
    sys.path.insert(0, str(repo))
    os.environ.pop("AGENTHUB_DATA_ROOT_MODE", None)
    os.environ.pop("AGENTHUB_TEST_DATA_ROOT", None)

    committed = {
        "status": "FAILED", "reason_code": "UNAUTHENTICATED",
        "launch_started": True, "launch": {"status": "STARTED"},
        "usage": {"total_tokens": 0, "input_tokens": 0, "output_tokens": 0},
        "quota_settlement": {
            "schema": "agenthub.l01.settlement/1", "action": "release_zero_token",
            "settled": False, "billable": True,
            "billing_disposition": "BILLABLE_STARTED",
            "daily_refund_eligible": False,
            "result": {"ok": False, "code": "ALREADY_COMMITTED"},
        },
    }
    zero_token_cost = {
        "status": "FAILED", "reason_code": "UNAUTHENTICATED",
        "launch_started": True, "launch": {"status": "STARTED"},
        "usage": {"total_tokens": 0,
                  "provider_reported_cost": {"amount": 0.02, "currency": "USD"}},
    }
    cases = [
        run_case(repo, "settlement-committed", committed),
        run_case(repo, "zero-token-positive-cost", zero_token_cost),
    ]
    print(json.dumps(cases, indent=2, ensure_ascii=False, default=str))
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(cases, indent=2, ensure_ascii=False, default=str) + "\n",
                       encoding="utf-8")
    ok = all(item["daily_used_after"] == 1 for item in cases)
    if not ok:
        print("COUNTEREXAMPLE: daily debit was refunded despite billable evidence",
              file=sys.stderr)
        return 1
    print("FIXED: both billable/unknown cases retained the daily debit")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())