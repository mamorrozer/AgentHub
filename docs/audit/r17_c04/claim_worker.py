# -*- coding: utf-8 -*-
"""Claim one Canary scope and print the result as JSON (used by concurrency tests)."""
from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> int:
    repo = Path(sys.argv[1]).resolve()
    data_root = Path(sys.argv[2]).resolve()
    work_dir = Path(sys.argv[3]).resolve()
    model = sys.argv[4] if len(sys.argv) > 4 else "hy4flash"
    kind = sys.argv[5] if len(sys.argv) > 5 else "canary_a_model_only"
    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))
    from agenthub_workers import canary_gate

    result = canary_gate.claim_execution(
        data_root=data_root,
        work_dir=work_dir,
        model=model,
        canary_kind=kind,
        approval_ref="C04-CONCURRENT",
    )
    print(json.dumps({
        "ok": bool(result.get("ok")),
        "code": result.get("code"),
        "claim_id": (result.get("claim") or {}).get("claim_id"),
    }, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
