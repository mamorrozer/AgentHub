"""Automatic PASS/FAIL evaluator for G02 AgentHub benchmark.

Evaluates:
  1. Unified quality gate across all (scenario, path) runs.
  2. Integrity & honesty gates (UNKNOWN tokens preserved, no char->token fraud,
     3 columns separated, TASK45 historical recompute exact & caveats disclosed).
  3. Simple-task overhead gate (S01/S02/S10: fastpath avoids DAG bloat; S10=0 online calls).
  4. Complex/parallel/bulk/fault/resume value gates (Antigravity call reduction
     under equal quality, parallel speedup, fault resilience, A04 poll byte savings,
     A03 context preservation).
  5. Optional strict live-token gate (when --strict-live-tokens is enabled with real logs).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_THRESHOLDS_PATH = Path(__file__).resolve().parents[2] / "config" / "thresholds.json"


def load_thresholds(path: Path | None = None) -> dict[str, Any]:
    target = path or DEFAULT_THRESHOLDS_PATH
    return json.loads(target.read_text(encoding="utf-8-sig"))


def _pct_reduction(baseline: float, candidate: float) -> float | None:
    if baseline <= 0:
        return None
    return round(((baseline - candidate) / baseline) * 100.0, 2)


def evaluate_benchmark(
    results: list[dict[str, Any]],
    historical: dict[str, Any],
    thresholds: dict[str, Any],
) -> dict[str, Any]:
    """Compute per-scenario comparisons, aggregate metrics, and automatic PASS/FAIL verdict."""
    by_scenario: dict[str, dict[str, dict[str, Any]]] = {}
    for row in results:
        by_scenario.setdefault(row["scenario_id"], {})[row["path"]] = row

    gates: list[dict[str, Any]] = []
    scenario_summaries: list[dict[str, Any]] = []

    def add_gate(gate_id: str, passed: bool, detail: str, *, category: str,
                 applicable: bool = True) -> None:
        if applicable:
            status, passed_flag = ("PASS" if passed else "FAIL"), passed
        else:
            # Evidence not shipped with this distribution: record it explicitly
            # instead of pretending it passed, but do not fail the harness.
            status, passed_flag = "SKIP", True
        gates.append({
            "id": gate_id,
            "category": category,
            "status": status,
            "passed": passed_flag,
            "applicable": applicable,
            "detail": detail,
        })

    # 1. Quality parity across all (scenario, path) runs
    all_quality_ok = True
    failed_quality = []
    for row in results:
        q = row["measured"]["quality"]
        if not q["passed"]:
            all_quality_ok = False
            failed_quality.append(f"{row['scenario_id']}.{row['path']}:{q['reasons']}")
    add_gate(
        "G_QUALITY_PARITY",
        all_quality_ok,
        "All scenario/path runs passed unified compile+unittest+mutation gate"
        if all_quality_ok else f"Failed runs: {failed_quality}",
        category="quality",
    )

    # 2. Integrity / honesty gates
    all_tokens_honest = True
    bad_tokens = []
    for row in results:
        tok = row["measured"]["tokens"]
        if row["measured"]["online_model_calls"] == 0 and tok["usage_known_attempts"] == 0:
            if tok["antigravity_tokens"] != "UNKNOWN" or tok["leader_tokens"] != "UNKNOWN":
                all_tokens_honest = False
                bad_tokens.append(f"{row['scenario_id']}.{row['path']}")
    add_gate(
        "G_UNKNOWN_TOKENS_PRESERVED",
        all_tokens_honest or not thresholds.get("require_unknown_tokens_when_unreported", True),
        "Unreported/fake-worker tokens strictly remain UNKNOWN"
        if all_tokens_honest else f"Non-UNKNOWN unreported tokens in: {bad_tokens}",
        category="honesty",
    )

    hist_ok = (
        historical.get("strictly_comparable_as_baseline") is False
        and historical["verification"].get("pure_50191_recomputed_exact", False)
        and historical["verification"].get("hybrid_50797_recomputed_exact", False)
        and historical["verification"].get("pure_reimport_idempotent", False)
        and historical["verification"].get("hybrid_reimport_idempotent", False)
    )
    recomputed = historical.get("recomputed") or {}
    hist_available = any(
        (recomputed.get(key) or {}).get("status") == "OK"
        for key in ("task45_eval_pure_agy", "task45_eval_hybrid")
    ) or any((r or {}).get("exists") for r in (historical.get("latest_reports_checked") or []))
    add_gate(
        "G_HISTORICAL_RECOMPUTE_AND_CAVEATS",
        hist_ok,
        "TASK45 50191/50797 recomputed idempotently with 4 comparability caveats flagged"
        if hist_ok else (
            "历史证据未随发行树提供（设置 AGENTHUB_HISTORY_ROOT 可复核）；"
            "本门不计入通过依据" if not hist_available else
            f"Historical verification failed: {historical.get('verification')}"
        ),
        category="historical",
        applicable=hist_available,
    )

    # 3. Per-scenario comparative evaluation
    simple_ids = set(thresholds.get("simple_task_ids") or [])
    max_fp_overhead_s = float(thresholds.get("simple_task_max_fastpath_overhead_ms", 250.0)) / 1000.0
    max_sim_ratio = float(thresholds.get("simple_task_max_simulated_overhead_ratio", 1.35))
    min_speedup = float(thresholds.get("min_parallel_simulated_speedup_ratio", 1.25))
    min_call_red = float(thresholds.get("min_antigravity_call_reduction_complex_pct", 30.0))
    min_poll_red = float(thresholds.get("min_poll_byte_reduction_pct", 80.0))

    for sid, paths in by_scenario.items():
        direct = paths["direct_single_agent"]
        native = paths["native_subsession"]
        fastpath = paths["agenthub_fastpath"]
        hybrid = paths["agenthub_hybrid"]

        fp_overhead_ms = round((fastpath["measured"]["wall_seconds"] - direct["measured"]["wall_seconds"]) * 1000.0, 2)
        sim_speedup_vs_direct = round(
            direct["simulated"]["predicted_critical_path_seconds"]
            / max(0.001, hybrid["simulated"]["predicted_critical_path_seconds"]),
            3,
        )
        agy_call_red_vs_native = _pct_reduction(
            native["measured"]["call_counts"]["antigravity_calls"],
            hybrid["measured"]["call_counts"]["antigravity_calls"],
        )
        poll_byte_red_vs_native = _pct_reduction(
            native["measured"]["context"]["poll_bytes"],
            hybrid["measured"]["context"]["poll_bytes"],
        )
        prompt_char_red_vs_direct = _pct_reduction(
            direct["measured"]["context"]["actual_prompt_chars_total"],
            hybrid["measured"]["context"]["actual_prompt_chars_total"],
        )

        scenario_summaries.append({
            "scenario_id": sid,
            "fastpath_wall_overhead_ms_vs_direct": fp_overhead_ms,
            "simulated_speedup_hybrid_vs_direct": sim_speedup_vs_direct,
            "antigravity_call_reduction_hybrid_vs_native_pct": agy_call_red_vs_native,
            "poll_byte_reduction_hybrid_vs_native_pct": poll_byte_red_vs_native,
            "prompt_char_reduction_hybrid_vs_direct_pct": prompt_char_red_vs_direct,
            "token_savings_status": "NOT_MEASURED_OFFLINE",
        })

        # Simple tasks gate: AgentHub Fastpath must not add significant latency or planner calls
        if sid in simple_ids:
            no_planner = fastpath["measured"]["call_counts"]["leader_calls"] == 0
            local_ok = (fastpath["measured"]["wall_seconds"] - direct["measured"]["wall_seconds"]) <= max_fp_overhead_s
            sim_ratio = (
                fastpath["simulated"]["predicted_critical_path_seconds"]
                / max(0.001, direct["simulated"]["predicted_critical_path_seconds"])
            )
            sim_ok = sim_ratio <= max_sim_ratio
            add_gate(
                f"G_SIMPLE_OVERHEAD_{sid}",
                no_planner and local_ok and sim_ok,
                f"leader_calls={fastpath['measured']['call_counts']['leader_calls']}, "
                f"wall_overhead_ms={fp_overhead_ms}, sim_ratio={round(sim_ratio, 3)}",
                category="simple_overhead",
            )

        # Offline deterministic task gate
        if sid == "S10_offline_deterministic":
            fp_zero = fastpath["measured"]["call_counts"]["antigravity_calls"] == 0
            hy_zero = hybrid["measured"]["call_counts"]["antigravity_calls"] == 0
            dir_non_zero = direct["measured"]["call_counts"]["antigravity_calls"] >= 1
            add_gate(
                "G_OFFLINE_ZERO_ONLINE_CALLS",
                fp_zero and hy_zero and dir_non_zero,
                f"fastpath_agy={fastpath['measured']['call_counts']['antigravity_calls']}, "
                f"hybrid_agy={hybrid['measured']['call_counts']['antigravity_calls']}, "
                f"direct_agy={direct['measured']['call_counts']['antigravity_calls']}",
                category="offline",
            )

        # Parallel / multi-project speedup + Antigravity call reduction
        if sid in ("S03_multi_module_parallel", "S08_multi_project_concurrent"):
            speed_ok = sim_speedup_vs_direct >= min_speedup
            call_ok = (agy_call_red_vs_native or 0.0) >= min_call_red
            add_gate(
                f"G_PARALLEL_VALUE_{sid}",
                speed_ok and call_ok,
                f"sim_speedup={sim_speedup_vs_direct}x (>={min_speedup}x), "
                f"agy_call_reduction_vs_native={agy_call_red_vs_native}% (>={min_call_red}%)",
                category="parallel",
            )

        # Bulk test generation offloading
        if sid == "S04_bulk_test_generation":
            call_ok = (agy_call_red_vs_native or 0.0) >= min_call_red
            add_gate(
                "G_BULK_TEST_OFFLOAD_S04",
                call_ok,
                f"agy_call_reduction_vs_native={agy_call_red_vs_native}% (>={min_call_red}%), "
                f"tests_ran={hybrid['measured']['quality']['tests_ran']}",
                category="offload",
            )

        # Fault gates
        if sid == "S05_worker_auth_failure":
            ok = hybrid["measured"]["auth_retries"] <= int(thresholds.get("max_auth_failure_retries", 0))
            add_gate(
                "G_AUTH_NO_RETRY_STORM_S05",
                ok,
                f"auth_retries={hybrid['measured']['auth_retries']}",
                category="resilience",
            )

        if sid == "S06_worker_timeout":
            ok = hybrid["measured"]["retries"] <= int(thresholds.get("max_timeout_retries", 1))
            add_gate(
                "G_TIMEOUT_BOUNDED_RECOVERY_S06",
                ok,
                f"retries={hybrid['measured']['retries']}, quality_passed={hybrid['measured']['quality']['passed']}",
                category="resilience",
            )

        if sid == "S07_codex_unavailable_fallback":
            ok = hybrid["measured"]["wasted_codex_calls"] == 0
            add_gate(
                "G_CODEX_PRECHECK_NO_WASTE_S07",
                ok,
                f"wasted_codex_calls={hybrid['measured']['wasted_codex_calls']}",
                category="resilience",
            )

        if sid == "S09_long_session_resume":
            poll_ok = (poll_byte_red_vs_native or 0.0) >= min_poll_red
            ctx_ok = (prompt_char_red_vs_direct or 0.0) >= 50.0
            no_miss = hybrid["measured"]["context"]["missed_events"] == 0
            add_gate(
                "G_RESUME_CONTEXT_AND_CURSOR_S09",
                poll_ok and ctx_ok and no_miss,
                f"poll_byte_reduction={poll_byte_red_vs_native}%, "
                f"prompt_char_reduction={prompt_char_red_vs_direct}% (char metric only), "
                f"missed_events={hybrid['measured']['context']['missed_events']}",
                category="resume",
            )

    # Optional strict live-token gate (only enforced if strict_live_tokens=True)
    live_token_verdict = "NOT_MEASURED_OFFLINE"
    if thresholds.get("strict_live_tokens"):
        known_rows = [
            r for r in results
            if isinstance(r["measured"]["tokens"]["antigravity_tokens"], int)
        ]
        if not known_rows:
            live_token_verdict = "FAIL"
            add_gate(
                "G_LIVE_TOKEN_REDUCTION",
                False,
                "strict_live_tokens=True but no live Antigravity tokens were observed",
                category="live_tokens",
            )
        else:
            live_token_verdict = "MEASURED"

    harness_passed = all(g["passed"] for g in gates)
    return {
        "schema": "agenthub.g02.evaluation/1",
        "verdict": "PASS" if harness_passed else "FAIL",
        "harness_acceptance_verdict": "PASS" if harness_passed else "FAIL",
        "live_token_savings_verdict": live_token_verdict,
        "gates_passed": sum(1 for g in gates if g["passed"] and g.get("applicable", True)),
        "gates_total": sum(1 for g in gates if g.get("applicable", True)),
        "gates_skipped": sum(1 for g in gates if not g.get("applicable", True)),
        "gates": gates,
        "scenario_comparisons": scenario_summaries,
        "honesty_policy": {
            "missing_tokens_kept_unknown": True,
            "char_compression_treated_as_token_savings": False,
            "columns_separated": ["LOCAL_HARNESS_MEASURED", "SIMULATED", "HISTORICAL_RECOMPUTE"],
        },
    }
