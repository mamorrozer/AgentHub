"""Report rendering (JSON + Markdown from template + CSV summary) for G02."""
from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_TEMPLATE_PATH = Path(__file__).resolve().parents[2] / "config" / "report_templates" / "BENCHMARK_REPORT_TEMPLATE.md"


def render_reports(
    *,
    results: list[dict[str, Any]],
    historical: dict[str, Any],
    evaluation: dict[str, Any],
    effops_root: Path,
    out_dir: Path,
    template_path: Path | None = None,
) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now(timezone.utc).isoformat()

    payload = {
        "schema": "agenthub.g02.report/1",
        "generated_at": generated_at,
        "effops_root": str(effops_root),
        "verdict": evaluation["verdict"],
        "harness_acceptance_verdict": evaluation["harness_acceptance_verdict"],
        "live_token_savings_verdict": evaluation["live_token_savings_verdict"],
        "evaluation": evaluation,
        "historical_recompute": historical,
        "runs": results,
    }

    json_path = out_dir / "benchmark_report.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    csv_path = out_dir / "benchmark_summary.csv"
    columns = [
        "scenario_id", "path", "evidence_column_measured", "wall_seconds_measured",
        "critical_path_seconds_measured", "antigravity_calls_measured",
        "external_worker_calls_measured", "local_launches_measured", "poll_calls_measured",
        "poll_bytes_measured", "retries_measured", "prompt_chars_measured",
        "antigravity_tokens_measured", "leader_tokens_measured", "quality_passed",
        "tests_ran", "simulated_critical_path_seconds", "simulated_model_calls",
        "simulated_antigravity_calls",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns)
        writer.writeheader()
        for row in results:
            m = row["measured"]
            s = row["simulated"]
            c = m["call_counts"]
            writer.writerow({
                "scenario_id": row["scenario_id"],
                "path": row["path"],
                "evidence_column_measured": m["evidence_column"],
                "wall_seconds_measured": m["wall_seconds"],
                "critical_path_seconds_measured": m["critical_path_seconds"],
                "antigravity_calls_measured": c["antigravity_calls"],
                "external_worker_calls_measured": c["external_worker_calls"],
                "local_launches_measured": c["local_launches"],
                "poll_calls_measured": c["poll_calls"],
                "poll_bytes_measured": m["context"]["poll_bytes"],
                "retries_measured": m["retries"],
                "prompt_chars_measured": m["context"]["actual_prompt_chars_total"],
                "antigravity_tokens_measured": m["tokens"]["antigravity_tokens"],
                "leader_tokens_measured": m["tokens"]["leader_tokens"],
                "quality_passed": m["quality"]["passed"],
                "tests_ran": m["quality"]["tests_ran"],
                "simulated_critical_path_seconds": s["predicted_critical_path_seconds"],
                "simulated_model_calls": s["predicted_model_calls"],
                "simulated_antigravity_calls": s["predicted_antigravity_calls"],
            })

    tpl_file = template_path or DEFAULT_TEMPLATE_PATH
    template = tpl_file.read_text(encoding="utf-8")

    hist_rows = _build_historical_table(historical)
    caveat_lines = "\n".join(
        f"- **{c['code']}** ({c['severity']}): {c['detail']}"
        for c in historical.get("comparability_caveats") or []
    )
    gate_rows = _build_gates_table(evaluation["gates"])
    matrix_rows = _build_matrix_table(results)
    compare_rows = _build_comparison_table(evaluation["scenario_comparisons"])

    rendered = (
        template
        .replace("{{GENERATED_AT}}", generated_at)
        .replace("{{EFFOPS_ROOT}}", str(effops_root))
        .replace("{{HARNESS_VERDICT}}", evaluation["harness_acceptance_verdict"])
        .replace("{{LIVE_TOKEN_VERDICT}}", evaluation["live_token_savings_verdict"])
        .replace("{{GATES_SUMMARY}}", f"{evaluation['gates_passed']}/{evaluation['gates_total']}")
        .replace("{{HISTORICAL_TABLE}}", hist_rows)
        .replace("{{HISTORICAL_CAVEATS}}", caveat_lines)
        .replace("{{COMPARISON_TABLE}}", compare_rows)
        .replace("{{MATRIX_TABLE}}", matrix_rows)
        .replace("{{GATES_TABLE}}", gate_rows)
    )
    md_path = out_dir / "BENCHMARK_REPORT.md"
    md_path.write_text(rendered, encoding="utf-8")

    return {"json": json_path, "csv": csv_path, "markdown": md_path}


def _build_historical_table(historical: dict[str, Any]) -> str:
    lines = [
        "| 工件来源 | 栏位 | Wall (s) | Worker 可观测 Token | Leader Token | 测试结果 | 复算一致性 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    rec = historical.get("recomputed") or {}
    ref = historical.get("reported_reference") or {}
    pure = rec.get("task45_eval_pure_agy") or {}
    hyb = rec.get("task45_eval_hybrid") or {}
    v14 = rec.get("v14_word_freq_latest")

    if pure.get("status") == "OK":
        lines.append(
            f"| `task45_eval_pure_agy` | HISTORICAL_RECOMPUTE | {ref.get('pure_wall_seconds')} | "
            f"{pure['a01_recompute']['totals']['total_tokens']} | UNKNOWN | "
            f"{pure['test_result'].get('ran_line')} | exact={historical['verification']['pure_50191_recomputed_exact']} |"
        )
    if hyb.get("status") == "OK":
        lines.append(
            f"| `task45_eval_hybrid` | HISTORICAL_RECOMPUTE | {ref.get('hybrid_full_recovery_wall_seconds')} (含恢复) | "
            f"{hyb['a01_recompute']['totals']['total_tokens']} | UNKNOWN | "
            f"{hyb['test_result'].get('ran_line')} | exact={historical['verification']['hybrid_50797_recomputed_exact']} |"
        )
    if v14:
        lines.append(
            f"| `V14词频统计` (最新 V1.4 真实运行) | HISTORICAL_RECOMPUTE | — | "
            f"{v14['worker_observable_tokens']} | UNKNOWN | "
            f"{(v14.get('tests') or {}).get('ran_line', 'UNKNOWN')} | repairs={v14.get('repairs')} |"
        )
    return "\n".join(lines)


def _build_comparison_table(comparisons: list[dict[str, Any]]) -> str:
    lines = [
        "| 场景 | Fastpath 额外延迟 vs Direct (ms) | Hybrid 仿真加速比 vs Direct | Hybrid Agy 调用降幅 vs Native (%) | Hybrid 轮询字节降幅 vs Native (%) | Hybrid Prompt 字符降幅 vs Direct (%) | 在线 Token 节省率 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for c in comparisons:
        lines.append(
            f"| `{c['scenario_id']}` | {c['fastpath_wall_overhead_ms_vs_direct']} | "
            f"{c['simulated_speedup_hybrid_vs_direct']}x | "
            f"{c['antigravity_call_reduction_hybrid_vs_native_pct']} | "
            f"{c['poll_byte_reduction_hybrid_vs_native_pct']} | "
            f"{c['prompt_char_reduction_hybrid_vs_direct_pct']} | "
            f"`{c['token_savings_status']}` |"
        )
    return "\n".join(lines)


def _build_matrix_table(results: list[dict[str, Any]]) -> str:
    lines = [
        "| 场景 | 路径 | [实测]本地Wall(s) | [实测]Agy/外/本地调用 | [实测]轮询(次/字节) | [实测]Prompt字符 | [实测]Token | [实测]质量(测试数) | [仿真]关键路径(s) | [仿真]模型/Agy调用 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        m = r["measured"]
        s = r["simulated"]
        cc = m["call_counts"]
        q = m["quality"]
        q_str = f"{'PASS' if q['passed'] else 'FAIL'} ({q['tests_ran']})"
        lines.append(
            f"| `{r['scenario_id']}` | `{r['path']}` | {m['wall_seconds']} | "
            f"{cc['antigravity_calls']}/{cc['external_worker_calls']}/{cc['local_launches']} | "
            f"{cc['poll_calls']}/{m['context']['poll_bytes']} | "
            f"{m['context']['actual_prompt_chars_total']} | "
            f"{m['tokens']['antigravity_tokens']} | {q_str} | "
            f"{s['predicted_critical_path_seconds']} | "
            f"{s['predicted_model_calls']}/{s['predicted_antigravity_calls']} |"
        )
    return "\n".join(lines)


def _build_gates_table(gates: list[dict[str, Any]]) -> str:
    lines = [
        "| Gate ID | 类别 | 判定 | 说明 |",
        "| --- | --- | --- | --- |",
    ]
    for g in gates:
        lines.append(f"| `{g['id']}` | {g['category']} | **{g['status']}** | {g['detail']} |")
    return "\n".join(lines)
