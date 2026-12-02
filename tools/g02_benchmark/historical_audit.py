"""Historical evidence recomputation and comparability audit (TASK45 + V1.4 + Backlog reports).

A clean distribution ships without the developer's run history.  Point
``AGENTHUB_HISTORY_ROOT`` at an evidence pack to re-audit real records; absent
files are reported as MISSING by the audit and never hard-fail the benchmark.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

# <dist> root: tools/g02_benchmark/historical_audit.py -> parents[2]
HISTORY_ROOT = Path(os.environ.get(
    "AGENTHUB_HISTORY_ROOT",
    str(Path(__file__).resolve().parents[2] / "evidence" / "historical"),
))
DEFAULT_TASK45_REPORT = HISTORY_ROOT / "task45" / "task45_benchmark_report.json"
DEFAULT_PURE_DIR = HISTORY_ROOT / "task45" / "task45_eval_pure_agy"
DEFAULT_HYBRID_DIR = HISTORY_ROOT / "task45" / "task45_eval_hybrid"
DEFAULT_V14_RUN_RESULT = HISTORY_ROOT / "v14" / "result.json"
DEFAULT_LATEST_REPORTS = [
    ("engineering_backlog_ab", HISTORY_ROOT / "engineering_backlog" / "REPORT_AB.md"),
    ("engineering_backlog_ce", HISTORY_ROOT / "engineering_backlog" / "REPORT.md"),
    ("task43_final", HISTORY_ROOT / "task43" / "TASK43_FINAL_REPORT.md"),
    ("v14_final_status", HISTORY_ROOT / "v14" / "V1.4_FINAL_STATUS_REPORT.md"),
    ("task45_benchmark", HISTORY_ROOT / "task45" / "TASK45_BENCHMARK_REPORT.md"),
]


def _load_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _recompute_project(project_dir: Path, effops: dict[str, Any]) -> dict[str, Any]:
    cost_ledger = effops["cost_ledger"]
    context_audit = effops["context_audit"]
    schedule_sim = effops["schedule_sim"]
    incremental = effops["incremental"]

    if not project_dir.is_dir():
        return {"status": "MISSING", "project": str(project_dir)}

    records = cost_ledger.scan(project_dir, include_aggregate=True)
    deduped, dropped = cost_ledger.dedupe(records)
    summary = cost_ledger.aggregate(deduped)
    summary["duplicates_dropped"] = dropped

    # Verify idempotent re-import (A01 requirement)
    per_attempt_only = [r for r in deduped if not r.aggregate]
    reimported, reimport_dropped = cost_ledger.dedupe(per_attempt_only + per_attempt_only)

    # Audit real contract.md prompts via A03
    contracts = []
    for contract_path in sorted(
        project_dir.glob(".agenthub_personal/antigravity/runs/RUN-*/work/inputs/contract.md")
    ):
        text = contract_path.read_text(encoding="utf-8", errors="replace")
        res = context_audit.audit(
            text,
            contract=text,
            budget_chars=24000,
            required_facts=["KVStore", "unittest"],
            observed_tokens=None,
        )
        contracts.append({
            "path": str(contract_path),
            "chars": res["chars"],
            "contract_occurrences": res["contract_occurrences"],
            "findings": res["findings"],
            "observed_tokens": res["observed_tokens"],
        })

    # Replay worker events via B04
    raw_events = []
    for log_path in sorted(project_dir.glob(".agenthub_personal/antigravity/runs/RUN-*/events.jsonl")):
        for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                raw_events.append(json.loads(line))
            except ValueError:
                continue
    replay = schedule_sim.replay(raw_events) if raw_events else {"evidence_kind": "MEASURED", "steps": 0, "makespan": None}

    # Test results & state inspection
    test_res = _load_json(project_dir / "results" / "test_results.json") or {}
    state = _load_json(project_dir / ".agenthub_personal" / "state.json") or {}
    steps = state.get("steps") or []
    failed_attempts = []
    for step in steps:
        for hist in step.get("attempt_history") or []:
            if hist.get("status") == "FAILED":
                failed_attempts.append({
                    "step_id": step.get("step_id"),
                    "agent": (hist.get("metrics") or {}).get("agent"),
                    "reason_code": hist.get("reason_code"),
                    "duration_seconds": (hist.get("metrics") or {}).get("duration_seconds"),
                    "tokens": (hist.get("metrics") or {}).get("tokens", "UNKNOWN"),
                })

    return {
        "status": "OK",
        "evidence_column": "HISTORICAL_RECOMPUTE",
        "project": str(project_dir),
        "a01_recompute": {
            "attempts": summary["attempts"],
            "usage_known_attempts": summary["usage_known_attempts"],
            "usage_unknown_attempts": summary["usage_unknown_attempts"],
            "coverage": summary["coverage"],
            "totals": summary["totals"],
            "by_client": summary["by_client"],
            "by_model": summary["by_model"],
            "by_role": summary["by_role"],
            "reimport_idempotent": (
                len(reimported) == len(per_attempt_only)
                and reimport_dropped == len(per_attempt_only)
            ),
        },
        "a03_contract_audit": contracts,
        "b04_replay": replay,
        "test_result": {
            "status": test_res.get("status", "UNKNOWN"),
            "ran_line": test_res.get("ran_line", "UNKNOWN"),
            "exit_code": test_res.get("exit_code"),
        },
        "failed_attempts_in_state": failed_attempts,
        "leader_tokens": "UNKNOWN",
        "local_steps_tokens": "UNKNOWN",
    }


def run_historical_audit(
    effops: dict[str, Any],
    *,
    task45_report_path: Path = DEFAULT_TASK45_REPORT,
    pure_dir: Path = DEFAULT_PURE_DIR,
    hybrid_dir: Path = DEFAULT_HYBRID_DIR,
    v14_run_path: Path = DEFAULT_V14_RUN_RESULT,
) -> dict[str, Any]:
    """Recompute TASK45 & V1.4 historical evidence and emit strict comparability caveats."""
    report_json = _load_json(task45_report_path)
    pure_recompute = _recompute_project(pure_dir, effops)
    hybrid_recompute = _recompute_project(hybrid_dir, effops)
    v14_result = _load_json(v14_run_path)

    v14_summary = None
    if v14_result:
        known_tokens = 0
        steps_summary = []
        for s in v14_result.get("steps") or []:
            tok = (s.get("metrics") or {}).get("tokens")
            if isinstance(tok, dict) and isinstance(tok.get("total_tokens"), int):
                known_tokens += tok["total_tokens"]
            steps_summary.append({
                "step_id": s.get("step_id"),
                "agent": s.get("agent"),
                "model": s.get("model") or "UNKNOWN",
                "status": s.get("status"),
                "duration_seconds": (s.get("metrics") or {}).get("duration_seconds"),
                "tokens": tok if tok is not None else "UNKNOWN",
            })
        v14_summary = {
            "project": v14_result.get("project"),
            "mode": v14_result.get("mode"),
            "status": v14_result.get("status"),
            "repairs": v14_result.get("repairs"),
            "tests": (v14_result.get("artifacts") or {}).get("tests"),
            "worker_observable_tokens": known_tokens,
            "leader_tokens": "UNKNOWN",
            "steps": steps_summary,
        }

    latest_reports = []
    for name, path in DEFAULT_LATEST_REPORTS:
        latest_reports.append({
            "id": name,
            "path": str(path),
            "exists": path.is_file(),
            "bytes": path.stat().st_size if path.is_file() else 0,
        })

    pure_reported = (report_json or {}).get("pure_antigravity") or {}
    hybrid_reported = (report_json or {}).get("hybrid") or {}

    pure_tokens_match = (
        pure_recompute.get("status") == "OK"
        and pure_recompute["a01_recompute"]["totals"]["total_tokens"] == 50191
    )
    hybrid_tokens_match = (
        hybrid_recompute.get("status") == "OK"
        and hybrid_recompute["a01_recompute"]["totals"]["total_tokens"] == 50797
    )

    caveats = [
        {
            "code": "TEST_SET_MISMATCH",
            "severity": "HIGH",
            "detail": (
                "Pure Antigravity produced 9 unit tests (Ran 9 tests in 0.011s) while "
                "Hybrid produced 10 unit tests (Ran 10 tests in 0.010s) and different src/kvstore.py outputs."
            ),
        },
        {
            "code": "ADAPTER_AND_MODEL_MISMATCH",
            "severity": "HIGH",
            "detail": (
                "Pure Antigravity ran antigravity-cli on both STEP-02 & STEP-03; Hybrid ran "
                "antigravity-cli on STEP-02 (25640 tokens), doubao on STEP-03 attempt 1 (FAILED, tokens UNKNOWN), "
                "and antigravity-cli-test on STEP-03 attempt 2 (25157 tokens, requested gemini-4-hydrogen-high)."
            ),
        },
        {
            "code": "FAILURE_RECOVERY_ASYMMETRY",
            "severity": "HIGH",
            "detail": (
                "Hybrid end-to-end 76.518s includes 30.743s doubao failure + 36.450s Leader inspect/repair/dispatch "
                "cycle (40.068s initial + 36.450s recovery), whereas Pure Antigravity 47.086s had zero failures."
            ),
        },
        {
            "code": "LEADER_USAGE_MISSING",
            "severity": "HIGH",
            "detail": (
                "Leader orchestration tokens (planning/status/repair/summarize) are not captured in child "
                "run_result.json files and remain UNKNOWN; 50191 and 50797 are worker-only partial totals."
            ),
        },
    ]

    return {
        "schema": "agenthub.g02.historical-audit/1",
        "evidence_column": "HISTORICAL_RECOMPUTE",
        "strictly_comparable_as_baseline": False,
        "reported_reference": {
            "pure_wall_seconds": pure_reported.get("wall_seconds", 47.086),
            "pure_observable_tokens": ((pure_reported.get("telemetry") or {}).get("tokens") or {}).get("total_tokens", 50191),
            "hybrid_initial_wall_seconds": hybrid_reported.get("wall_seconds", 40.068),
            "hybrid_full_recovery_wall_seconds": 76.518,
            "hybrid_initial_observable_tokens": ((hybrid_reported.get("telemetry") or {}).get("tokens") or {}).get("total_tokens", 25640),
            "hybrid_full_recovery_observable_tokens": 50797,
        },
        "recomputed": {
            "task45_eval_pure_agy": pure_recompute,
            "task45_eval_hybrid": hybrid_recompute,
            "v14_word_freq_latest": v14_summary,
        },
        "verification": {
            "pure_50191_recomputed_exact": pure_tokens_match,
            "hybrid_50797_recomputed_exact": hybrid_tokens_match,
            "pure_reimport_idempotent": pure_recompute.get("a01_recompute", {}).get("reimport_idempotent", False),
            "hybrid_reimport_idempotent": hybrid_recompute.get("a01_recompute", {}).get("reimport_idempotent", False),
        },
        "comparability_caveats": caveats,
        "latest_reports_checked": latest_reports,
    }
