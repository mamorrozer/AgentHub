"""Small, honest performance harness for external workers.

It measures what can be measured locally, with tiny sample sizes:

* success / blocker reason
* queue wait (prepare), execution seconds (start -> terminal)
* artifact quality from an explicit rubric (0-100)
* model id and obtainable usage (tokens) when the client reports them

It deliberately does **not** call itself a benchmark.  The user's observation
that Doubao takes roughly twice as long is stored as an initial observation
(``NOT_A_BENCHMARK``) next to, not instead of, the measured numbers.
"""
from __future__ import annotations

import json
import statistics
from datetime import datetime, timezone
from pathlib import Path

from . import discovery as discovery_mod
from . import runner
from .paths import evidence_root

SCHEMA = "agenthub.external-workers.perf/1"
TASK_CLASSES = {
    "structured_text": {
        "prompt": ('Return only this JSON and nothing else: '
                   '{"answer": 42, "note": "agenthub-task46"}'),
        "output_schema": {
            "type": "object",
            "properties": {"answer": {"type": "integer"}, "note": {"type": "string"}},
            "required": ["answer", "note"], "additionalProperties": False,
        },
        "expected_artifacts": [
            {"path": "client_report.json", "schema": "agenthub.client-report/1"},
        ],
    },
    "file_write": {
        "prompt": ('Create a file named answer.json in the current working directory '
                   'whose content is exactly: {"answer": 42, "note": "agenthub-task46"}. '
                   'Do not create any other file. When finished, reply with only that JSON object.'),
        "output_schema": {
            "type": "object",
            "properties": {"answer": {"type": "integer"}, "note": {"type": "string"}},
            "required": ["answer", "note"], "additionalProperties": False,
        },
        "expected_artifacts": [{"path": "answer.json"}],
    },
}


def quality_score(record, task_class):
    """Deterministic 0-100 rubric; never inferred from the client's own claim."""
    score = 0
    detail = {}
    artifacts = (record.get("artifacts") or {})
    verified = bool(artifacts.get("verified"))
    detail["artifact_verified"] = verified
    if verified:
        score += 40
    report = next((item for item in (artifacts.get("artifacts") or [])
                   if item.get("path") == "client_report.json"), None)
    structured_ok = bool(report and report.get("schema_match"))
    if detail["artifact_verified"] and not report:
        structured_ok = True  # file_write class has no report artifact
    detail["structured_output_valid"] = structured_ok
    if structured_ok:
        score += 30
    if record.get("status") == "RESULT_READY":
        score += 10
    if record.get("usage") or record.get("model_id"):
        score += 10
    if record.get("exec_seconds") is not None:
        score += 10
    return score, detail


def run_case(client, *, project="agenthub", task_class="structured_text", counter=200,
             discovery=None, deadline_seconds=180):
    spec = TASK_CLASSES[task_class]
    task = runner.make_task(client, spec["prompt"],
                            expected_artifacts=spec["expected_artifacts"],
                            counter=counter)
    try:
        adapter, cfg, root = runner.build_adapter(client, project=project,
                                                  discovery=discovery)
        adapter.config["output_schema"] = spec["output_schema"]
        if client.startswith("workbuddy"):
            adapter.timeout_seconds = 60
        record = runner.run(client, task, adapter=adapter, project=project,
                            deadline_seconds=deadline_seconds)
    except Exception as exc:  # noqa: BLE001
        record = {"status": "ERROR", "reason_code": type(exc).__name__,
                  "reason_detail": str(exc)[:300], "exec_seconds": None,
                  "queue_seconds": None}
    record["task_class"] = task_class
    record["perf_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    record["success"] = record.get("status") == "RESULT_READY"
    score, detail = quality_score(record, task_class)
    record["quality_score"] = score
    record["quality_detail"] = detail
    return record


def append(record, path=None):
    target = Path(path) if path else evidence_root() / "perf" / "runs.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    return target


def _load(path=None):
    target = Path(path) if path else evidence_root() / "perf" / "runs.jsonl"
    if not target.is_file():
        return []
    records = []
    for line in target.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(json.loads(line))
    return records


def summarize(records=None, path=None):
    records = records if records is not None else _load(path)
    by_client = {}
    for record in records:
        client = record.get("client_id") or "unknown"
        entry = by_client.setdefault(client, {
            "runs": 0, "successes": 0, "queue": [], "exec": [], "quality": [],
            "statuses": {}, "models": set(), "usage": [], "exec_success": [],
        })
        entry["runs"] += 1
        entry["successes"] += 1 if record.get("success") else 0
        for key, bucket in (("queue_seconds", "queue"), ("exec_seconds", "exec"),
                            ("quality_score", "quality")):
            value = record.get(key)
            if isinstance(value, (int, float)):
                entry[bucket].append(float(value))
        if record.get("success") and isinstance(record.get("exec_seconds"), (int, float)):
            entry["exec_success"].append(float(record["exec_seconds"]))
        status = record.get("status") or "UNKNOWN"
        entry["statuses"][status] = entry["statuses"].get(status, 0) + 1
        reason = record.get("reason_code")
        if reason:
            entry.setdefault("reasons", {})
            entry["reasons"][reason] = entry["reasons"].get(reason, 0) + 1
        if record.get("model_id"):
            entry["models"].add(record["model_id"])
        if isinstance(record.get("usage"), dict):
            entry["usage"].append(record["usage"])

    clients = {}
    for client, entry in by_client.items():
        clients[client] = {
            "runs": entry["runs"],
            "success_rate": round(entry["successes"] / entry["runs"], 3) if entry["runs"] else 0,
            "queue_median_seconds": round(statistics.median(entry["queue"]), 2) if entry["queue"] else None,
            "exec_median_seconds": round(statistics.median(entry["exec"]), 2) if entry["exec"] else None,
            "exec_median_seconds_success_only": (round(statistics.median(entry["exec_success"]), 2)
                                                if entry["exec_success"] else None),
            "exec_p95_seconds": (round(statistics.quantiles(entry["exec"], n=20)[-1], 2)
                                 if len(entry["exec"]) >= 5 else None),
            "quality_median": round(statistics.median(entry["quality"]), 1) if entry["quality"] else None,
            "statuses": entry["statuses"],
            "reason_codes": entry.get("reasons") or {},
            "models": sorted(entry["models"]),
            "quota": {
                "observable": bool(entry["usage"]),
                "usage_samples": entry["usage"][:3],
                "purchase": "never automatic",
            },
        }

    doubao = clients.get("doubao-cli") or clients.get("doubao") or {}
    codex = clients.get("codex") or {}
    ratio = None
    basis = "insufficient successful samples (ratio withheld)"
    doubao_exec = doubao.get("exec_median_seconds_success_only")
    codex_exec = codex.get("exec_median_seconds_success_only")
    if doubao_exec and codex_exec:
        ratio = round(doubao_exec / codex_exec, 2)
        basis = ("median exec seconds over successful runs: doubao %.2f / codex %.2f"
                 % (doubao_exec, codex_exec))

    summary = {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sample_note": "N is single-digit per client; treat as directional evidence, not a benchmark.",
        "task_classes": list(TASK_CLASSES),
        "clients": clients,
        "doubao_vs_codex_latency_ratio": {
            "measured_ratio": ratio,
            "basis": basis,
            "interpretation": "DIRECTIONAL_ONLY",
        },
        "initial_observation": {
            "statement": "Doubao wall-clock is close to twice the Codex run on the same task.",
            "source": "user observation (2026-12-01)",
            "status": "NOT_A_BENCHMARK",
            "note": ("Kept as a starting hypothesis only.  The harness records real per-run "
                     "numbers; it does not promote one operator observation to a benchmark."),
        },
    }
    target = Path(path) if path else evidence_root() / "perf" / "perf_summary.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary
