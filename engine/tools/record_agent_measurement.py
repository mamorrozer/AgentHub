"""Append a measured external Agent task (e.g. an independent Codex reviewer).

Source JSON must contain actual client identity/configuration and timestamped
task evidence. This records client wall time; provider usage stays unknown
unless explicitly reported. It does not create a dispatch or acceptance.
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_profile import record_measurement, validate_profile
from tools.collect_telemetry import _elapsed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--evidence", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        evidence = Path(args.evidence).resolve()
        raw = evidence.read_bytes()
        source = json.loads(raw)
        required = ("run_id", "attempt_id", "client_id", "agent", "model", "effort", "client_version",
                    "started_at", "finished_at", "task_class", "complexity", "client_source", "outcome")
        if any(not isinstance(source.get(k), str) or not source[k].strip() for k in required):
            raise ValueError("complete actual identity, configuration, outcome and timestamps required")
        duration = _elapsed(source["started_at"], source["finished_at"])
        if duration is None:
            raise ValueError("invalid measured timestamps")
        record = {"record_id": "external:" + source["run_id"], "observation_type": "BENCHMARK_MEASURED",
                  "agent": source["agent"], "client_version": source["client_version"], "model": source["model"],
                  "effort": source["effort"], "task_class": source["task_class"], "complexity": source["complexity"],
                  "outcome": source["outcome"], "accepted": None,
                  "latency_ms": None, "duration_ms": duration, "cost_usd": None,
                  "input_tokens": None, "output_tokens": None,
                  "dimensions": {"client_id": source["client_id"], "client_source": source["client_source"],
                                 "model_request_parameters": source.get("model_request_parameters", {}),
                                 "queue_wait_ms": _elapsed(source.get("queued_at"), source["started_at"]),
                                 "execution_ms": duration,
                                 "end_to_end_ms": _elapsed(source.get("queued_at") or source["started_at"], source["finished_at"]),
                                 "failure_reason": source.get("failure_reason"),
                                 "rework_count": source.get("rework_count"),
                                 "usage_status": "UNKNOWN", "wall_time_source": "EXTERNAL_TASK_CLIENT_TIMESTAMPS"},
                  "provenance": {"run_ref": source["run_id"], "attempt_ref": source["attempt_id"],
                                 "source_kind": "BENCHMARK_MEASURED", "evidence_uri": str(evidence),
                                 "evidence_sha256": hashlib.sha256(raw).hexdigest(),
                                 "started_at": source["started_at"], "finished_at": source["finished_at"]}}
        profile = json.loads(Path(args.profile).read_text(encoding="utf-8"))
        if any(item["record_id"] == record["record_id"] for item in profile["measurements"]):
            raise ValueError("duplicate measured run")
        profile = record_measurement(profile, record)
        validate_profile(profile)
        Path(args.output).write_text(json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"status": "RECORDED", "record_id": record["record_id"], "duration_ms": duration,
                          "accepted": None, "routing_mode": "ADVISORY_ONLY"}))
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"status": "BLOCKED", "error_type": type(exc).__name__}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
