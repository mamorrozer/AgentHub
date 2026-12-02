"""Collect read-only ledger/PlanStore evidence into the existing profile schema.

No client invocation, benchmark generation, or routing mutation. Synthetic
workloads executed by real clients are BENCHMARK_MEASURED, never production.
Missing measurements stay null/UNKNOWN and acceptance requires review evidence.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_profile import validate_profile, profile_statistics


def _hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _rows(path, table):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM " + table)]


def _elapsed(start, end):
    if not start or not end:
        return None
    try:
        a = datetime.fromisoformat(start.replace("Z", "+00:00"))
        b = datetime.fromisoformat(end.replace("Z", "+00:00"))
        value = (b - a).total_seconds() * 1000
        return round(value, 3) if a.tzinfo and b.tzinfo and value >= 0 else None
    except (ValueError, TypeError):
        return None


def _usage(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    if not isinstance(raw, dict):
        return None, None, None
    def number(key, integer=False):
        value = raw.get(key)
        expected = int if integer else (int, float)
        return value if type(value) in ((int,) if integer else (int, float)) and value >= 0 else None
    return number("input_tokens", True), number("output_tokens", True), number("cost_usd")


def collect(ledger_path, *, runtime_root, plan_store=None, workload="synthetic", task_class="UNKNOWN",
            complexity="UNKNOWN", client_version="UNKNOWN", effort="UNKNOWN"):
    if workload not in {"synthetic", "production"}:
        raise ValueError("workload must be synthetic or production")
    runtime = Path(runtime_root).resolve()
    rows = _rows(ledger_path, "runs")
    steps = _rows(plan_store, "plan_steps") if plan_store else []
    by_run = {s["run_id"]: s for s in steps if s.get("run_id")}
    counts = {}
    for row in rows:
        counts[row["task_id"]] = counts.get(row["task_id"], 0) + (1 if row.get("launch_count", 0) else 0)
    output, excluded = [], []
    for row in rows:
        run = row["run_id"]
        step = by_run.get(run, {})
        # Execution_mode is a persisted source fact. Mock/local rows never
        # become actual-client measurements merely because they have timings.
        if row.get("execution_mode") not in {"CLI_ARTIFACT_WORKER", "NATIVE_MCP_WORKER"}:
            excluded.append({"run_id": run, "reason": "NOT_ACTUAL_CLIENT_EXECUTION"})
            continue
        launch_path = None
        evidence_path = row.get("evidence_path")
        if evidence_path:
            candidate = Path(evidence_path)
            if not candidate.is_absolute():
                candidate = runtime / candidate
            candidate = candidate.resolve()
            if candidate.is_relative_to(runtime):
                possible = candidate.parent / "supervisor" / "launch.json"
                if possible.is_file():
                    launch_path = possible
        launch = _read_json(launch_path) if launch_path else {}
        if launch.get("run_id") != run or not row.get("launch_count"):
            excluded.append({"run_id": run, "reason": "NO_VERIFIED_LAUNCH_RECORD"})
            continue
        attempt = launch.get("attempt_id")
        if not attempt or (step.get("attempt_id") and step["attempt_id"] != attempt):
            excluded.append({"run_id": run, "reason": "ATTEMPT_ID_MISMATCH_OR_MISSING"})
            continue
        start = launch.get("started_at") or row.get("start_ts")
        outcome_path = launch_path.parent / "outcome.json" if launch_path else None
        process_outcome = _read_json(outcome_path) if outcome_path and outcome_path.is_file() else {}
        # Review transitions may rewrite plan_steps.ended_at. The immutable
        # attempt marker records execution completion before review waiting.
        marker = None
        if launch_path:
            step_dir = launch_path.parent.parent.parent
            for path in step_dir.glob("attempt-*-ended.json"):
                record = _read_json(path)
                if (record.get("attempt_id") == attempt and record.get("phase") == "ended"
                        and record.get("task_id") == row.get("task_id")):
                    marker = {"path": str(path), "sha256": _hash(path), **record}
                    break
        end = row.get("end_ts") or (marker or {}).get("recorded_at")
        if not end and step.get("review_status") not in {"ACCEPTED", "REJECTED"}:
            end = step.get("ended_at")
        duration = _elapsed(start, end)
        if duration is None:
            excluded.append({"run_id": run, "reason": "NO_EXACT_TERMINAL_TIMESTAMP",
                             "persisted_interval_ms": _elapsed(start, row.get("updated_at"))})
            continue
        accepted = None
        if step.get("review_status") in {"ACCEPTED", "REJECTED"}:
            proof = step.get("review_evidence_path")
            path = Path(proof) if proof else None
            if path and not path.is_absolute():
                path = runtime / path
            if path and path.resolve().is_relative_to(runtime) and path.is_file():
                if _hash(path) == step.get("review_evidence_sha256"):
                    accepted = step["review_status"] == "ACCEPTED"
        outcome = "UNCERTAIN"
        if row["state"] in {"COMPLETED", "RECONCILED"} and row.get("exit_code") == 0:
            outcome = "SUCCESS"  # execution success; not review acceptance
        if row.get("exit_code") not in (None, 0) or row["state"] == "ABANDONED":
            outcome = "FAILURE"
        incoming, outgoing, cost = _usage(row.get("provider_usage"))
        observation = "BENCHMARK_MEASURED" if workload == "synthetic" else "PRODUCTION_MEASURED"
        output.append({
            "record_id": "ledger:" + run, "observation_type": observation,
            "agent": row.get("agent_id") or row.get("adapter_id") or "UNKNOWN",
            "client_version": client_version, "model": row.get("model_id") or "UNKNOWN",
            "effort": effort, "task_class": task_class, "complexity": complexity,
            "outcome": outcome, "accepted": accepted,
            "latency_ms": None, "duration_ms": duration,
            "cost_usd": cost, "input_tokens": incoming, "output_tokens": outgoing,
            "dimensions": {
                "client_id": row.get("adapter_id") or "UNKNOWN", "session_id": row.get("session_id") or "UNKNOWN",
                "queue_wait_ms": _elapsed(row.get("created_at"), start),
                "execution_ms": duration, "end_to_end_ms": _elapsed(row.get("created_at"), end),
                "execution_terminal_source": "ATTEMPT_ENDED_MARKER" if marker else "EXECUTION_RECORD",
                "first_response_latency": "UNKNOWN", "rework_launches_for_task": max(0, counts[row["task_id"]] - 1),
                "failure_reason": (process_outcome.get("reason")
                                   if process_outcome.get("reason") not in (None, "EXITED")
                                   else row.get("error_code") or (None if outcome == "SUCCESS" else "UNKNOWN")),
                "ledger_error_code": row.get("error_code"),
                "cli_process_launches": row.get("launch_count", 0), "provider_request_count": "UNKNOWN",
                "execution_success_is_acceptance": False, "workload": workload,
            },
            "provenance": {"run_ref": run, "attempt_ref": attempt, "source_kind": observation,
                           "evidence_uri": str(launch_path), "evidence_sha256": _hash(launch_path),
                           "ledger_uri": str(Path(ledger_path).resolve()), "ledger_sha256": _hash(ledger_path),
                           "started_at": start, "finished_at": end,
                           "execution_terminal_evidence": ({"path": marker["path"], "sha256": marker["sha256"]}
                                                           if marker else None),
                           "plan_store_uri": str(Path(plan_store).resolve()) if plan_store else None,
                           "plan_store_sha256": _hash(plan_store) if plan_store else None},
        })
    return output, excluded


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--runtime-root", required=True)
    parser.add_argument("--plan-store")
    parser.add_argument("--initial", default=str(Path(__file__).resolve().parents[1] / "profiles/initial_profile.json"))
    parser.add_argument("--output", required=True)
    parser.add_argument("--workload", choices=("synthetic", "production"), default="synthetic")
    parser.add_argument("--task-class", default="UNKNOWN")
    parser.add_argument("--complexity", default="UNKNOWN")
    parser.add_argument("--client-version", default="UNKNOWN")
    parser.add_argument("--effort", default="UNKNOWN")
    args = parser.parse_args(argv)
    try:
        profile = _read_json(args.initial)
        records, excluded = collect(args.ledger, runtime_root=args.runtime_root, plan_store=args.plan_store,
                                    workload=args.workload, task_class=args.task_class, complexity=args.complexity,
                                    client_version=args.client_version, effort=args.effort)
        ids = {record["record_id"] for record in profile["measurements"]}
        profile["measurements"].extend(record for record in records if record["record_id"] not in ids)
        validate_profile(profile)
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report = {"schema": "agenthub.telemetry-collection/1", "measurements": len(records),
                  "excluded": excluded, "routing_mode": "ADVISORY_ONLY", "automatic_route_changes": 0,
                  "benchmark_statistics": profile_statistics(profile, observation_type="BENCHMARK_MEASURED"),
                  "production_statistics": profile_statistics(profile)}
        target.with_suffix(".report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"status": "COLLECTED", "measurements": len(records), "excluded": len(excluded),
                          "output": str(target.resolve()), "routing_mode": "ADVISORY_ONLY"}))
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(json.dumps({"status": "BLOCKED", "error_type": type(exc).__name__}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
