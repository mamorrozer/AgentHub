"""Reconcile archived trial metrics offline. Never convert unknown costs to savings."""
from collections import Counter
import json
from pathlib import Path
from statistics import median
import sys

if __package__:
    from .trial import CASES, digest, frozen
else:
    from trial import CASES, digest, frozen


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def summarize(pairs, extra, metrics):
    require([r["name"] for r in pairs] == list(CASES), "incomplete or duplicate comparison")
    rows = pairs + extra
    require(len({r["run"] for r in rows}) == len(rows), "duplicate run")
    attempts = []
    outcomes = Counter()
    for row in rows:
        result = row.get("worker", row)
        events = result["attempts"]
        require(0 < len(events) <= row["limit"], "missing or excess attempts")
        attempts.extend(events)
        if "worker" in row:
            files = frozen(row["name"])[0]
            require(row["snapshot"] == digest(files), "baseline mismatch")
            if json.loads(files["brief.json"]).get("independent"):
                require(result["reviewed"] and row["route"]["selected"] == "TEAM",
                        "required review absent")
        if "applied" not in row:
            require(result["status"] in ("BLOCKED", "FAILED"), "missing application record")
            outcomes[result["status"]] += 1
            continue
        check = row["applied"]["check"]
        require(row["applied"]["status"] == "APPLIED" and row["applied"]["review_id"]
                and result["status"] == "CHECK_EXIT_ZERO" and "hidden" in result["gates"]
                and check["status"] == "PASS" and check["exit_code"] == 0 and check["tests"] > 0
                and check["failures"] == check["errors"] == check["skipped"] == 0,
                "unverified delivery")
        if result["reviewed"]:
            require(events[-1]["role"] == "review" and events[-1]["status"] == "ok"
                    and f"review-{result['repairs']}.json" in result["audit"], "review evidence absent")
        outcomes["APPLIED"] += 1

    costs = [event["usage"] for event in attempts if event["usage"] is not None]
    sums = {}
    for key in ("input_tokens", "output_tokens"):
        require(all(type(c[key]) is int and c[key] >= 0 for c in costs), "invalid usage")
        sums[key] = sum(c[key] for c in costs)
    require(len(attempts) == metrics["attempts"] and len(costs) == metrics["observed_events"]
            and sums == metrics["partial_usage"], "attempt totals differ")
    if len(costs) != len(attempts):
        require(metrics["worker_tokens_total"] is None, "incomplete worker totals")
    # R18 recorded a single DIRECT batch. No per-pair or delegated leader meter existed.
    for key in ("delegated_leader_tokens", "subscription_cost", "worker_tokens_total", "savings"):
        require(key in metrics and metrics[key] is None, "unknown R18 metric: " + key)
    for pair in pairs:
        for key in ("leader_tokens", "worker_tokens_total", "subscription_cost", "leader_wall_seconds"):
            require(key in pair and pair[key] is None, "unknown R18 pair metric: " + key)
    first = metrics["direct_batch"]["first"]
    counters = metrics["direct_batch"]["final"]
    keys = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
            "output_tokens", "reasoning_output_tokens", "total_tokens")
    for row in (first, counters):
        require(all(type(row.get(k)) is int and row[k] >= 0 for k in keys), "invalid raw counter")
        require(row["cached_input_tokens"] <= row["input_tokens"]
                and row["reasoning_output_tokens"] <= row["output_tokens"]
                and row["total_tokens"] == row["input_tokens"] + row["output_tokens"],
                "inconsistent token counters")
    require(all(first[k] <= counters[k] for k in keys), "counter reset")
    require(type(metrics["direct_batch"]["uncached_plus_output"]) is int, "invalid derived count")
    direct = counters["input_tokens"] - counters["cached_input_tokens"] + counters["output_tokens"]
    require(direct == metrics["direct_batch"]["uncached_plus_output"], "DIRECT counter mismatch")
    return dict(pairs=len(pairs), all_runs=dict(outcomes), attempts=len(attempts),
                known_usage=len(costs), partial=sums, direct_batch=direct, savings=None,
                median_controller_seconds=median(r["worker"]["seconds"] for r in pairs))


if __name__ == "__main__":
    root = Path(sys.argv[1])
    print(json.dumps(summarize(*(json.loads((root / f"{name}.json").read_bytes())
                                 for name in ("pairs", "extra", "metrics"))), indent=2))
