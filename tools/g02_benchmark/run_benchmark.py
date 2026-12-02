"""G02 one-click benchmark runner for AgentHub performance & value acceptance.

Usage:
    python run_benchmark.py [--out results] [--strict-live-tokens] [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

G02_ROOT = Path(__file__).resolve().parent
# <dist>/tools/g02_benchmark -> <dist>/tools (so ``g02_benchmark`` imports)
SRC_ROOT = G02_ROOT.parent
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from g02_benchmark.effops_bridge import load_effops  # noqa: E402
from g02_benchmark.evaluator import evaluate_benchmark, load_thresholds  # noqa: E402
from g02_benchmark.historical_audit import run_historical_audit  # noqa: E402
from g02_benchmark.reporter import render_reports  # noqa: E402
from g02_benchmark.runners import PATHS, run_scenario_path  # noqa: E402
from g02_benchmark.scenarios import load_scenarios  # noqa: E402


def run_all(
    *,
    out_dir: Path | None = None,
    scenarios_path: Path | None = None,
    thresholds_path: Path | None = None,
    effops_root: Path | None = None,
    strict_live_tokens: bool = False,
    scenario_filter: list[str] | None = None,
) -> dict:
    effops = load_effops(effops_root)
    thresholds = load_thresholds(thresholds_path)
    if strict_live_tokens:
        thresholds["strict_live_tokens"] = True

    scenarios = load_scenarios(scenarios_path)
    if scenario_filter:
        wanted = set(scenario_filter)
        scenarios = [s for s in scenarios if s["id"] in wanted]

    historical = run_historical_audit(effops)
    cost_model = thresholds["simulation_cost_model"]

    results = []
    for scenario in scenarios:
        for path_name in PATHS:
            results.append(run_scenario_path(scenario, path_name, effops, cost_model))

    evaluation = evaluate_benchmark(results, historical, thresholds)
    written = render_reports(
        results=results,
        historical=historical,
        evaluation=evaluation,
        effops_root=effops["root"],
        out_dir=out_dir or (G02_ROOT / "results"),
    )
    return {
        "verdict": evaluation["verdict"],
        "harness_acceptance_verdict": evaluation["harness_acceptance_verdict"],
        "live_token_savings_verdict": evaluation["live_token_savings_verdict"],
        "gates_passed": evaluation["gates_passed"],
        "gates_total": evaluation["gates_total"],
        "runs": len(results),
        "artifacts": {k: str(v) for k, v in written.items()},
        "evaluation": evaluation,
        "historical_recompute": historical,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="G02 AgentHub performance & value benchmark")
    parser.add_argument("--out", default=str(G02_ROOT / "results"), help="Output directory for reports")
    parser.add_argument("--scenarios", default=None, help="Path to benchmark_scenarios.json")
    parser.add_argument("--thresholds", default=None, help="Path to thresholds.json")
    parser.add_argument("--effops-root", default=None, help="Directory containing engineering_ops/")
    parser.add_argument("--strict-live-tokens", action="store_true", help="Fail unless live model tokens are observed")
    parser.add_argument("--scenario", action="append", dest="scenarios_filter", default=None,
                        help="Run only specified scenario id(s)")
    parser.add_argument("--json", action="store_true", help="Print JSON summary")
    args = parser.parse_args(argv)

    summary = run_all(
        out_dir=Path(args.out),
        scenarios_path=Path(args.scenarios) if args.scenarios else None,
        thresholds_path=Path(args.thresholds) if args.thresholds else None,
        effops_root=Path(args.effops_root) if args.effops_root else None,
        strict_live_tokens=args.strict_live_tokens,
        scenario_filter=args.scenarios_filter,
    )

    if args.json:
        compact = {k: v for k, v in summary.items() if k not in ("evaluation", "historical_recompute")}
        print(json.dumps(compact, ensure_ascii=False, indent=2))
    else:
        print(
            f"[G02] verdict={summary['verdict']} "
            f"live_tokens={summary['live_token_savings_verdict']} "
            f"gates={summary['gates_passed']}/{summary['gates_total']} "
            f"runs={summary['runs']}"
        )
        for name, path in summary["artifacts"].items():
            print(f"  {name}: {path}")
        for gate in summary["evaluation"]["gates"]:
            if not gate["passed"]:
                print(f"  [FAIL] {gate['id']}: {gate['detail']}")

    return 0 if summary["verdict"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
