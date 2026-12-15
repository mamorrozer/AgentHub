"""Versioned local agent profile primitives; never invoke clients or edit routing."""
from __future__ import annotations

import copy
import math
import re
import statistics
from datetime import date, datetime
from typing import Any, Iterable

PROFILE_SCHEMA_VERSION = "1.0.0"
USER_OBSERVED = "USER_OBSERVED"
BENCHMARK_MEASURED = "BENCHMARK_MEASURED"
PRODUCTION_MEASURED = "PRODUCTION_MEASURED"
OBSERVATION_TYPES = {USER_OBSERVED, BENCHMARK_MEASURED, PRODUCTION_MEASURED}
MEASUREMENT_TYPES = {BENCHMARK_MEASURED, PRODUCTION_MEASURED}
VALID_OUTCOMES = {"SUCCESS", "FAILURE", "UNCERTAIN"}
MEDIAN_MIN_SAMPLE_SIZE = 3
P95_MIN_SAMPLE_SIZE = 20
PRODUCTION_RECOMMENDATION_MIN_SAMPLE_SIZE = 20


class ProfileValidationError(ValueError):
    pass


def _required_text(obj: dict[str, Any], key: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ProfileValidationError(f"{key} is required")
    return value


def _valid_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ProfileValidationError(f"{field} is required")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ProfileValidationError(f"{field} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ProfileValidationError(f"{field} must include a timezone")
    return parsed


def validate_profile(profile: dict[str, Any]) -> None:
    if not isinstance(profile, dict):
        raise ProfileValidationError("profile must be an object")
    if profile.get("schema_version") != PROFILE_SCHEMA_VERSION:
        raise ProfileValidationError("unsupported schema_version")
    _required_text(profile, "profile_id")
    for key in ("observations", "measurements"):
        if not isinstance(profile.get(key), list):
            raise ProfileValidationError(f"{key} must be a list")
    for observation in profile["observations"]:
        _validate_observation(observation)
    for record in profile["measurements"]:
        _validate_measurement(record)


def _validate_observation(observation: dict[str, Any]) -> None:
    if not isinstance(observation, dict) or observation.get("observation_type") != USER_OBSERVED:
        raise ProfileValidationError("observations must have observation_type USER_OBSERVED")
    if observation.get("status") != "PROVISIONAL":
        raise ProfileValidationError("user observations must be PROVISIONAL")
    subject = observation.get("subject")
    if not isinstance(subject, dict):
        raise ProfileValidationError("observation subject is required")
    _required_text(subject, "agent")
    if "model" not in subject:
        raise ProfileValidationError("observation subject model is required; use null when unknown")
    if subject.get("model") is not None and not isinstance(subject.get("model"), str):
        raise ProfileValidationError("observation model must be text or null")
    if not isinstance(observation.get("dimensions"), dict):
        raise ProfileValidationError("observation dimensions must be an object")
    provenance = observation.get("provenance")
    if not isinstance(provenance, dict):
        raise ProfileValidationError("observation provenance is required")
    _required_text(provenance, "source")
    if provenance.get("source_kind") != "USER_REPORT":
        raise ProfileValidationError("user observation provenance source_kind must be USER_REPORT")
    date_text = _required_text(provenance, "date")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_text) is None:
        raise ProfileValidationError("user observation date must be YYYY-MM-DD")
    try:
        date.fromisoformat(date_text)
    except ValueError as exc:
        raise ProfileValidationError("user observation date must be YYYY-MM-DD") from exc


def _validate_measurement(record: dict[str, Any]) -> None:
    if not isinstance(record, dict) or record.get("observation_type") not in MEASUREMENT_TYPES:
        raise ProfileValidationError("measurements must be BENCHMARK_MEASURED or PRODUCTION_MEASURED")
    required_fields = ("record_id", "agent", "client_version", "model", "effort", "task_class", "complexity",
                       "outcome", "accepted", "latency_ms", "duration_ms", "cost_usd", "input_tokens",
                       "output_tokens", "dimensions", "provenance")
    missing = [key for key in required_fields if key not in record]
    if missing:
        raise ProfileValidationError("missing required measurement fields: " + ", ".join(missing))
    for key in ("record_id", "agent", "client_version", "model", "effort", "task_class", "complexity"):
        _required_text(record, key)
    if record.get("outcome") not in VALID_OUTCOMES:
        raise ProfileValidationError("invalid outcome")
    accepted = record.get("accepted")
    if accepted is not True and accepted is not False and accepted is not None:
        raise ProfileValidationError("accepted must be true, false, or null")
    for key in ("latency_ms", "duration_ms", "cost_usd", "input_tokens", "output_tokens"):
        value = record.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0):
            raise ProfileValidationError(f"{key} must be a non-negative finite number or null")
        if key in {"input_tokens", "output_tokens"} and value is not None and not isinstance(value, int):
            raise ProfileValidationError(f"{key} must be a non-negative integer or null")
    if not isinstance(record.get("dimensions"), dict):
        raise ProfileValidationError("dimensions must be an object")
    provenance = record.get("provenance")
    if not isinstance(provenance, dict):
        raise ProfileValidationError("measurement provenance is required")
    for key in ("run_ref", "attempt_ref", "evidence_uri", "evidence_sha256", "source_kind"):
        _required_text(provenance, key)
    evidence_hash = provenance["evidence_sha256"]
    if len(evidence_hash) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in evidence_hash):
        raise ProfileValidationError("evidence_sha256 must contain 64 hexadecimal characters")
    if provenance.get("source_kind") != record["observation_type"]:
        raise ProfileValidationError("measurement source_kind must match observation_type")
    started = provenance.get("started_at")
    finished = provenance.get("finished_at")
    if started is not None or finished is not None:
        start_dt = _valid_timestamp(started, "started_at")
        finish_dt = _valid_timestamp(finished, "finished_at")
        if finish_dt < start_dt:
            raise ProfileValidationError("finished_at must not precede started_at")
    elif record.get("duration_ms") is None:
        raise ProfileValidationError("measurement requires started_at/finished_at or duration_ms")


def record_measurement(profile: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    """Return a validated profile copy with one complete measured record appended."""
    validate_profile(profile)
    item = copy.deepcopy(record)
    _validate_measurement(item)
    updated = copy.deepcopy(profile)
    updated["measurements"].append(item)
    validate_profile(updated)
    return updated


def _matches(record: dict[str, Any], agent: str | None, model: str | None, effort: str | None,
             task_class: str | None, complexity: str | None,
             dimensions: dict[str, Any] | None) -> bool:
    for key, expected in (("agent", agent), ("model", model), ("effort", effort),
                          ("task_class", task_class), ("complexity", complexity)):
        if expected is not None and record.get(key) != expected:
            return False
    actual = record.get("dimensions", {})
    return all(actual.get(key) == value for key, value in (dimensions or {}).items())


def _median(values: list[int | float]) -> tuple[str, int | float | None]:
    if not values:
        return "UNKNOWN", None
    if len(values) < MEDIAN_MIN_SAMPLE_SIZE:
        return "INSUFFICIENT_SAMPLES", None
    return "MEASURED", statistics.median(values)


def _latency_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    values = sorted(r["latency_ms"] for r in rows if r.get("latency_ms") is not None)
    median_status, median = _median(values)
    p95 = None
    if len(values) >= P95_MIN_SAMPLE_SIZE:
        p95 = values[math.ceil(0.95 * len(values)) - 1]
    return {"sample_count": len(values), "median_status": median_status, "median": median,
            "median_min_sample_size": MEDIAN_MIN_SAMPLE_SIZE, "p95": p95,
            "p95_min_sample_size": P95_MIN_SAMPLE_SIZE}


def _group_key(row: dict[str, Any]) -> tuple[str, str, str, str, str]:
    return (row["agent"], row["model"], row["effort"], row["task_class"], row["complexity"])


def _group_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    resolved = [r for r in rows if r["outcome"] in {"SUCCESS", "FAILURE"}]
    accepted = [r for r in rows if r["accepted"] is not None]
    costs = [r["cost_usd"] for r in rows if r["cost_usd"] is not None]
    inputs = [r["input_tokens"] for r in rows if r["input_tokens"] is not None]
    outputs = [r["output_tokens"] for r in rows if r["output_tokens"] is not None]
    cost_status, cost_median = _median(costs)
    input_status, input_median = _median(inputs)
    output_status, output_median = _median(outputs)
    return {
        "measurement_count": len(rows), "success_sample_count": len(resolved),
        "success_rate": sum(r["outcome"] == "SUCCESS" for r in resolved) / len(resolved) if resolved else None,
        "acceptance_sample_count": len(accepted),
        "acceptance_rate": sum(r["accepted"] is True for r in accepted) / len(accepted) if accepted else None,
        "uncertain_count": sum(r["outcome"] == "UNCERTAIN" for r in rows),
        "latency_ms": _latency_summary(rows),
        "cost_usd": {"status": cost_status, "sample_count": len(costs), "median": cost_median},
        "tokens": {"status": "MEASURED" if inputs or outputs else "UNKNOWN",
                   "input_status": input_status, "input_sample_count": len(inputs), "input_median": input_median,
                   "output_status": output_status, "output_sample_count": len(outputs), "output_median": output_median},
    }


def profile_statistics(profile: dict[str, Any], *, agent: str | None = None, model: str | None = None,
                        effort: str | None = None, task_class: str | None = None,
                        complexity: str | None = None, dimensions: dict[str, Any] | None = None,
                        observation_type: str = PRODUCTION_MEASURED) -> dict[str, Any]:
    """Report one measurement class; medians are withheld until their group has three samples."""
    validate_profile(profile)
    if observation_type not in MEASUREMENT_TYPES:
        raise ProfileValidationError("statistics observation_type must be a measured type")
    observations = [o for o in profile["observations"]
                    if (agent is None or o["subject"]["agent"] == agent)
                    and (model is None or o["subject"]["model"] == model)
                    and all(o["dimensions"].get(k) == v for k, v in (dimensions or {}).items())]
    rows = [r for r in profile["measurements"] if r["observation_type"] == observation_type and
            _matches(r, agent, model, effort, task_class, complexity, dimensions)]
    excluded = {kind: sum(r["observation_type"] == kind for r in profile["measurements"])
                for kind in sorted(MEASUREMENT_TYPES) if kind != observation_type}
    grouped: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(_group_key(row), []).append(row)
    group_summaries = []
    for key, group_rows in sorted(grouped.items()):
        summary = _group_stats(group_rows)
        summary.update(dict(zip(("agent", "model", "effort", "task_class", "complexity"), key)))
        group_summaries.append(summary)
    result = {"observation_type": observation_type, "agent": agent, "model": model,
              "effort": effort, "task_class": task_class, "complexity": complexity,
              "dimensions_filter": copy.deepcopy(dimensions or {}),
              "user_observation_count": len(observations), "measurement_count": len(rows),
              "excluded_measurement_counts": excluded, "groups": group_summaries}
    if len(group_summaries) == 1:
        result.update(group_summaries[0])
    else:
        result.update({"success_sample_count": None, "success_rate": None,
                       "acceptance_sample_count": None, "acceptance_rate": None, "uncertain_count": None,
                       "latency_ms": {"sample_count": sum(g["latency_ms"]["sample_count"] for g in group_summaries),
                                      "median_status": "MULTIPLE_COMPARISON_GROUPS" if group_summaries else "UNKNOWN",
                                      "median": None, "median_min_sample_size": MEDIAN_MIN_SAMPLE_SIZE,
                                      "p95": None, "p95_min_sample_size": P95_MIN_SAMPLE_SIZE},
                       "cost_usd": {"status": "MULTIPLE_COMPARISON_GROUPS" if group_summaries else "UNKNOWN",
                                    "sample_count": sum(g["cost_usd"]["sample_count"] for g in group_summaries), "median": None},
                       "tokens": {"status": "MULTIPLE_COMPARISON_GROUPS" if group_summaries else "UNKNOWN",
                                  "input_sample_count": sum(g["tokens"]["input_sample_count"] for g in group_summaries),
                                  "input_median": None, "output_sample_count": sum(g["tokens"]["output_sample_count"] for g in group_summaries),
                                  "output_median": None}})
    return result


def build_recommendation(profile: dict[str, Any], *, candidates: Iterable[str],
                         task_class: str | None = None, complexity: str | None = None,
                         effort: str | None = None, routing_config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Recommend a production agent/model for one workload scope; never mutate routing."""
    validate_profile(profile)
    if not all(isinstance(value, str) and value.strip() for value in (task_class, complexity, effort)):
        return {"status": "COMPARISON_SCOPE_REQUIRED", "action": "NO_CHANGE", "suggested_agent": None,
                "minimum_samples": PRODUCTION_RECOMMENDATION_MIN_SAMPLE_SIZE, "routing_mutated": False,
                "based_on": {"observation_type": PRODUCTION_MEASURED}}
    scored = []
    for agent in candidates:
        stats = profile_statistics(profile, agent=agent, task_class=task_class,
                                   complexity=complexity, effort=effort,
                                   observation_type=PRODUCTION_MEASURED)
        for group in stats["groups"]:
            if group["success_sample_count"] >= PRODUCTION_RECOMMENDATION_MIN_SAMPLE_SIZE and group["success_rate"] is not None:
                scored.append((group["success_rate"], agent, group["model"], group))
    if not scored:
        return {"status": "INSUFFICIENT_MEASURED_DATA", "action": "NO_CHANGE", "suggested_agent": None,
                "minimum_samples": PRODUCTION_RECOMMENDATION_MIN_SAMPLE_SIZE, "routing_mutated": False,
                "based_on": {"observation_type": PRODUCTION_MEASURED}}
    # Alphabetical ordering is only a deterministic tie-break, not a quality signal.
    scored.sort(key=lambda row: (-row[0], row[1], row[2]))
    _, agent, model, stats = scored[0]
    return {"status": "ADVISORY", "action": "REVIEW_CANDIDATE", "suggested_agent": agent,
            "suggested_model": model,
            "based_on": {"observation_type": PRODUCTION_MEASURED,
                         "task_class": task_class, "complexity": complexity, "effort": effort,
                         "success_sample_count": stats["success_sample_count"], "success_rate": stats["success_rate"],
                         "acceptance_sample_count": stats["acceptance_sample_count"], "acceptance_rate": stats["acceptance_rate"]},
            "routing_mutated": False}
