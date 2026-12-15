#!/usr/bin/env python3
"""Repro: distinct valid task ids collide in L01 history/export paths.

ID_PATTERN permits '/', while history._safe_task_id replaces it with '_' and
truncates to 120 chars.  'T/A' and 'T_A' therefore share one history and one
export file; read_history/export_task mix both tasks and verify_export does not
bind the export document to the requested task_id.

Run against B01 or the merge worktree:
    python -B audit/r17_b07/repro_l01_history_collision.py --repo <repo-root>
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    args = ap.parse_args()
    repo = Path(args.repo).resolve()
    sys.path.insert(0, str(repo))
    os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
    os.environ["AGENTHUB_TEST_DATA_ROOT"] = tempfile.mkdtemp(prefix="r17-b07-hist-data-")

    from l01 import history
    from agenthub_workers.ids import ID_RE

    proj = Path(tempfile.mkdtemp(prefix="r17-b07-hist-proj-"))
    ids = ("T/A", "T_A")
    paths = {tid: history.history_path(proj, tid).name for tid in ids}
    valid = {tid: bool(ID_RE.fullmatch(tid)) for tid in ids}
    base = {
        "schema": "agenthub.worker-result/1", "task_id": "T/A", "plan_id": "P",
        "step_id": "S", "run_id": "R-A", "attempt_id": "A1", "client_id": "codex-deep",
        "status": "RESULT_READY", "reason_code": "OK",
        "artifacts": [{"path": "a.txt", "sha256": "0" * 64, "bytes": 1}],
        "usage": {}, "requested_model": "m", "reported_model": "m",
        "result_at": "2026-01-01T00:00:00Z",
    }
    history.append_history(proj, base)
    history.append_history(proj, dict(base, task_id="T_A", run_id="R-B",
                                      attempt_id="B1",
                                      artifacts=[{"path": "b.txt", "sha256": "1" * 64,
                                                  "bytes": 2}]))
    seen_by_second = [(e["task_id"], e["run_id"]) for e in history.read_history(proj, "T_A")]
    exported = history.export_task(proj, "T_A")
    print({
        "valid_ids": valid,
        "history_paths": paths,
        "same_history_path": paths["T/A"] == paths["T_A"],
        "entries_seen_by_T_A": seen_by_second,
        "export_document_task_id": exported["task_id"],
        "export_attempt_count": exported["attempt_count"],
        "export_latest_task_id": exported["latest_attempt"]["task_id"],
        "verify_checks": history.verify_export(proj, "T_A")["checks"],
    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
