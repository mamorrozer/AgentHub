"""Deterministic synthetic benchmark data; this module never launches clients."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from agent_profile import BENCHMARK_MEASURED, PROFILE_SCHEMA_VERSION, profile_statistics, record_measurement


def _canonical_hash(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def build_synthetic_profile():
    profile = {"schema_version": PROFILE_SCHEMA_VERSION, "profile_id": "synthetic-benchmark-v1",
               "observations": [], "measurements": []}
    for agent, model, base_latency, failure_at in (
        ("synthetic-a", "fixture-model-a", 400, 23),
        ("synthetic-b", "fixture-model-b", 700, 17),
    ):
        for index in range(24):
            latency = base_latency + index * 13
            outcome = "FAILURE" if index == failure_at else "SUCCESS"
            started = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=index)
            finished = started + timedelta(milliseconds=latency)
            row = {
                "observation_type": BENCHMARK_MEASURED,
                "record_id": f"synthetic-{agent}-{index:02d}",
                "agent": agent, "client_version": "synthetic-harness-1.0",
                "model": model, "effort": "fixed-medium", "task_class": "synthetic_fixture",
                "complexity": "fixed", "outcome": outcome,
                "accepted": index % 5 != 4 if outcome == "SUCCESS" else False,
                "latency_ms": latency, "duration_ms": latency,
                "cost_usd": None, "input_tokens": None, "output_tokens": None,
                "dimensions": {"task_type": "synthetic_fixture", "difficulty": "fixed", "replicate": index},
            }
            row["provenance"] = {
                "source_kind": BENCHMARK_MEASURED,
                "run_ref": "synthetic-benchmark-v1",
                "attempt_ref": row["record_id"],
                "started_at": started.isoformat().replace("+00:00", "Z"),
                "finished_at": finished.isoformat().replace("+00:00", "Z"),
                "evidence_uri": f"synthetic://synthetic-benchmark-v1/{row['record_id']}",
                "evidence_sha256": _canonical_hash(row),
            }
            profile = record_measurement(profile, row)
    return profile


def run_synthetic_benchmark():
    profile = build_synthetic_profile()
    agents = sorted({row["agent"] for row in profile["measurements"]})
    return {"fixture_kind": "SYNTHETIC_ONLY", "profile_id": profile["profile_id"],
            "statistics": {agent: profile_statistics(profile, agent=agent,
                         task_class="synthetic_fixture", complexity="fixed", effort="fixed-medium",
                         observation_type=BENCHMARK_MEASURED) for agent in agents},
            "production_recommendation": None, "routing_mutated": False}
