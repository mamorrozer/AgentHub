"""A01 — end-to-end call cost ledger.

Inputs are the artefacts AgentHub already writes:

* ``*.run-result/2``   (``agenthub.antigravity.run-result/2``) — one file per
  attempt, carries ``client_report.usage``, model and duration;
* ``events.jsonl``     (``agenthub.worker-event/1``)           — timeline of the
  same run (prepare -> running -> terminal), used for queue vs exec split;
* client ``*.json``    (``agenthub.client-report/1``)          — Codex/Doubao
  style reports with nested usage;
* ``project-telemetry``(``agenthub.personal.project-telemetry/1``) — aggregate
  only; imported but flagged ``aggregate`` so it can never be double counted
  against the per-run rows it summarises.

Rules that the rest of the code depends on:

* one attempt = one record; the dedupe key is ``(run_id, attempt_id)`` and the
  payload hash, so importing the same file twice (or a copied evidence dump)
  never doubles the totals;
* a record without reported tokens has ``usage = None`` and is counted as
  ``usage_unknown`` — UNKNOWN is never turned into 0 and never into "free";
* prices and remaining quota are out of scope: only observed token counts.
"""
from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Any, Iterable

SCHEMA = "agenthub.effops.cost/1"

PROVIDER_BY_CLIENT = {
    "antigravity": "google",
    "antigravity-cli": "google",
    "agy": "google",
    "codex": "openai",
    "codex-cli": "openai",
    "doubao": "bytedance",
    "doubao-cli": "bytedance",
    "workbuddy": "tencent",
    "workbuddy-headless": "tencent",
    "opencode": "local-proxy",
    "opencode-cli": "local-proxy",
    "local": "none",
}

USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens",
                "cache_write_tokens", "thinking_tokens", "total_tokens")


def _as_float(value):
    return round(float(value), 3) if isinstance(value, (int, float)) else None


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


@dataclass
class CostRecord:
    run_id: str
    attempt_id: str | None
    client: str
    provider: str
    model_requested: str | None
    model_observed: str | None
    status: str | None
    role: str = "worker"
    plan_id: str | None = None
    task_id: str | None = None
    step_id: str | None = None
    session_id: str | None = None
    exec_seconds: float | None = None
    queue_seconds: float | None = None
    usage: dict | None = None
    usage_source: str = "reported"
    started_at: str | None = None
    finished_at: str | None = None
    error_code: str | None = None
    aggregate: bool = False
    source: str = ""
    extra: dict = field(default_factory=dict)

    def key(self) -> str:
        payload = json.dumps({
            "run_id": self.run_id,
            "attempt_id": self.attempt_id,
            "client": self.client,
            "model": self.model_observed,
            "status": self.status,
            "usage": self.usage,
            "exec": self.exec_seconds,
        }, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]

    @property
    def usage_known(self) -> bool:
        return bool(self.usage) and any(
            isinstance(self.usage.get(field), int) for field in USAGE_FIELDS)

    def as_dict(self) -> dict:
        data = asdict(self)
        data["schema"] = SCHEMA
        data["usage_known"] = self.usage_known
        data["dedupe_key"] = self.key()
        return data


def _usage_from(report: dict | None):
    """Find the first usage block, including the real nesting
    ``collect_artifacts.data.client_report.usage``."""
    if not isinstance(report, dict):
        return None
    stack = [report]
    while stack:
        node = stack.pop(0)
        if not isinstance(node, dict):
            continue
        candidate = node.get("usage")
        if isinstance(candidate, dict) and any(
                isinstance(candidate.get(field), int) for field in USAGE_FIELDS):
            return {field: candidate[field] for field in USAGE_FIELDS
                    if isinstance(candidate.get(field), int)}
        stack.extend(v for v in node.values() if isinstance(v, dict))
    return None


def _records_from_events(path: Path) -> dict[str, dict]:
    timeline: dict[str, dict] = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return timeline
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        run_id = event.get("run_id")
        if not run_id:
            continue
        entry = timeline.setdefault(run_id, {"run_id": run_id, "attempt_id": event.get("attempt_id")})
        name = event.get("event")
        values = event.get("values") or {}
        at = event.get("at")
        if name == "PREPARED" or (name == "STATE_TRANSITION" and values.get("to") == "PREPARED"):
            entry["prepared_at"] = at
        if name == "STATE_TRANSITION" and values.get("to") == "RUNNING":
            entry["started_at"] = at
        if name == "STATE_TRANSITION" and values.get("to") in {
                "RESULT_READY", "FAILED", "CANCELLED", "TIMEOUT", "BLOCKED", "CLEANED"}:
            entry.setdefault("finished_at", at)
            entry.setdefault("status", values.get("to"))
            entry.setdefault("error_code", values.get("reason_code"))
    return timeline


def _parse_run_result(body: dict, path: Path, timeline: dict[str, dict]) -> CostRecord:
    run_id = body.get("run_id") or path.parent.name.split("__")[0]
    client = body.get("client_id") or "unknown"
    collect = body.get("collect_artifacts") or {}
    report = collect.get("client_report") or {}
    usage = _usage_from(collect) or _usage_from(report)
    usage_source = "reported"
    if usage is None and body.get("real_client_status") == "VERIFIED":
        usage_source = "unreported"
    attempt = (timeline.get(run_id) or {}).get("attempt_id")
    return CostRecord(
        run_id=run_id,
        attempt_id=attempt or collect.get("attempt_id") or body.get("attempt_id"),
        client=client,
        provider=PROVIDER_BY_CLIENT.get(client, "unknown"),
        model_requested=collect.get("requested_model") or report.get("requested_model"),
        model_observed=report.get("reported_model") or collect.get("model_id"),
        status=body.get("final_status") or collect.get("status"),
        plan_id=collect.get("plan_id"),
        task_id=body.get("task_id") or collect.get("task_id"),
        step_id=collect.get("step_id"),
        session_id=body.get("session_id") or collect.get("session_id"),
        exec_seconds=_as_float(body.get("duration_seconds")),
        queue_seconds=_queue_seconds(timeline.get(run_id)),
        usage=usage,
        usage_source=usage_source,
        started_at=(timeline.get(run_id) or {}).get("started_at"),
        finished_at=(timeline.get(run_id) or {}).get("finished_at"),
        error_code=(timeline.get(run_id) or {}).get("error_code"),
        source=str(path),
        extra={"schema": body.get("schema"), "poll_count": body.get("poll_count")},
    )


def _queue_seconds(entry: dict | None):
    if not entry:
        return None
    started = entry.get("started_at")
    prepared = entry.get("prepared_at")
    if not prepared or not started:
        return None
    try:
        from datetime import datetime
        return round((datetime.fromisoformat(started) - datetime.fromisoformat(prepared)).total_seconds(), 3)
    except ValueError:
        return None


def _parse_client_report(body: dict, path: Path) -> CostRecord:
    return CostRecord(
        run_id=str(body.get("run_id") or path.stem),
        attempt_id=body.get("attempt_id"),
        client=str(body.get("client_id") or "unknown"),
        provider=PROVIDER_BY_CLIENT.get(str(body.get("client_id")), "unknown"),
        model_requested=body.get("model_id"),
        model_observed=body.get("model_id"),
        status="RESULT_READY" if body.get("text") is not None else "UNKNOWN",
        task_id=body.get("task_id"),
        session_id=body.get("session_id"),
        usage=_usage_from(body),
        usage_source="reported" if _usage_from(body) else "unreported",
        source=str(path),
        extra={"schema": body.get("schema")},
    )


def _parse_telemetry(body: dict, path: Path) -> list[CostRecord]:
    """Aggregate project telemetry: imported, flagged, never summed twice."""
    tokens = body.get("tokens") or {}
    known = isinstance(tokens.get("total_tokens"), int)
    records = []
    for agent, block in (body.get("by_agent") or {}).items():
        agent_tokens = (block or {}).get("tokens") or {}
        merged = {field: agent_tokens[field] for field in USAGE_FIELDS
                  if isinstance(agent_tokens.get(field), int)}
        records.append(CostRecord(
            run_id="TELEMETRY:%s:%s" % (path.stem, agent),
            attempt_id=None,
            client=agent,
            provider=PROVIDER_BY_CLIENT.get(agent, "unknown"),
            model_requested=None,
            model_observed=None,
            status="AGGREGATE",
            role="aggregate",
            exec_seconds=_as_float((block or {}).get("duration_seconds")),
            usage=merged or None,
            usage_source="reported" if merged else "unreported",
            aggregate=True,
            source=str(path),
            extra={"model_requests": (block or {}).get("model_requests"),
                   "local_launches": (block or {}).get("local_launches"),
                   "steps": (block or {}).get("steps"),
                   "tokens_known": known},
        ))
    return records


def scan(root: str | Path, *, include_aggregate: bool = True) -> list[CostRecord]:
    root = Path(root)
    found: list[CostRecord] = []
    if not root.exists():
        return found
    for path in sorted(root.rglob("*.json")) + sorted(root.rglob("*.jsonl")):
        name = path.name.lower()
        if name == "events.jsonl":
            continue  # merged into run_result by run_id
        if path.suffix.lower() == ".jsonl":
            continue
        body = _load_json(path)
        if not isinstance(body, dict):
            continue
        schema = str(body.get("schema") or "")
        if "run-result" in schema or {"run_id", "final_status"} <= set(body):
            timeline = _records_from_events(path.parent / "events.jsonl")
            found.append(_parse_run_result(body, path, timeline))
        elif schema == "agenthub.client-report/1":
            found.append(_parse_client_report(body, path))
        elif schema.endswith("project-telemetry/1"):
            if include_aggregate:
                found.extend(_parse_telemetry(body, path))
    return found


def dedupe(records: Iterable[CostRecord]) -> tuple[list[CostRecord], int]:
    seen: dict[str, CostRecord] = {}
    dropped = 0
    for record in records:
        key = record.key()
        if key in seen:
            dropped += 1
            continue
        seen[key] = record
    return list(seen.values()), dropped


def aggregate(records: Iterable[CostRecord]) -> dict:
    """Sum only per-attempt rows; aggregates are reported separately."""
    per_attempt = [r for r in records if not r.aggregate]
    totals = {field: 0 for field in USAGE_FIELDS}
    known = 0
    unknown = 0
    by_client: dict[str, dict] = {}
    by_provider: dict[str, dict] = {}
    by_model: dict[str, dict] = {}
    by_role: dict[str, dict] = {"leader": {"requests": 0, "total_tokens": 0},
                                "worker": {"requests": 0, "total_tokens": 0}}
    failures = {"count": 0, "spent_tokens": 0, "seconds": 0.0}

    for record in per_attempt:
        bucket = by_client.setdefault(record.client, {
            "requests": 0, "usage_known": 0, "usage_unknown": 0, "total_tokens": 0,
            "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0,
            "exec_seconds": 0.0, "failed_requests": 0, "spent_tokens": 0, "spent_seconds": 0.0,
        })
        bucket["requests"] += 1
        role = by_role.setdefault(record.role, {"requests": 0, "total_tokens": 0})
        role["requests"] += 1
        provider = by_provider.setdefault(record.provider, {"requests": 0, "total_tokens": 0})
        provider["requests"] += 1
        model = by_model.setdefault(record.model_observed or "UNKNOWN",
                                    {"requests": 0, "total_tokens": 0})
        model["requests"] += 1
        if isinstance(record.exec_seconds, (int, float)):
            bucket["exec_seconds"] = round(bucket["exec_seconds"] + record.exec_seconds, 3)
        if record.usage_known:
            known += 1
            bucket["usage_known"] += 1
            for field in USAGE_FIELDS:
                if field == "total_tokens":
                    continue          # added once below; avoids double counting
                value = record.usage.get(field)
                if isinstance(value, int):
                    totals[field] += value
                    bucket[field] = bucket.get(field, 0) + value
            total = record.usage.get("total_tokens") or 0
            totals["total_tokens"] += total
            bucket["total_tokens"] += total
            role["total_tokens"] += total
            provider["total_tokens"] += total
            model["total_tokens"] += total
        else:
            unknown += 1
            bucket["usage_unknown"] += 1
        if record.status not in {"RESULT_READY", "COMPLETED", "AGGREGATE", "CLEANED", None}:
            failures["count"] += 1
            bucket["failed_requests"] += 1
            spent = (record.usage or {}).get("total_tokens") or 0
            if spent:
                bucket["spent_tokens"] += spent
                failures["spent_tokens"] += spent
            if isinstance(record.exec_seconds, (int, float)):
                bucket["spent_seconds"] = round(bucket["spent_seconds"] + record.exec_seconds, 3)
                failures["seconds"] = round(failures["seconds"] + record.exec_seconds, 3)

    return {
        "schema": SCHEMA + ".summary",
        "attempts": len(per_attempt),
        "usage_known_attempts": known,
        "usage_unknown_attempts": unknown,
        "coverage": round(known / len(per_attempt), 3) if per_attempt else 0.0,
        "totals": totals,
        "by_client": by_client,
        "by_provider": by_provider,
        "by_model": by_model,
        "by_role": by_role,
        "failures": failures,
        "note": ("tokens are observed values only; missing usage stays UNKNOWN; "
                 "no price or remaining quota is inferred"),
    }


def export_json(records: Iterable[CostRecord], summary: dict, path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": SCHEMA + ".export",
        "summary": summary,
        "records": [r.as_dict() for r in records],
    }
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def export_csv(records: Iterable[CostRecord], path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    columns = ["run_id", "attempt_id", "client", "provider", "role", "model_observed",
               "status", "exec_seconds", "queue_seconds", "usage_known",
               "input_tokens", "output_tokens", "cache_read_tokens", "total_tokens",
               "aggregate", "source"]
    with target.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for record in records:
            data = record.as_dict()
            usage = record.usage or {}
            writer.writerow({
                "run_id": data["run_id"], "attempt_id": data["attempt_id"],
                "client": data["client"], "provider": data["provider"],
                "role": data["role"], "model_observed": data["model_observed"],
                "status": data["status"], "exec_seconds": data["exec_seconds"],
                "queue_seconds": data["queue_seconds"], "usage_known": data["usage_known"],
                "input_tokens": usage.get("input_tokens", ""),
                "output_tokens": usage.get("output_tokens", ""),
                "cache_read_tokens": usage.get("cache_read_tokens", ""),
                "total_tokens": usage.get("total_tokens", ""),
                "aggregate": data["aggregate"], "source": data["source"],
            })
    return target


def export_markdown(summary: dict, path: str | Path, *, title="Cost ledger") -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# %s" % title, "", "_tokens are observed only; UNKNOWN stays UNKNOWN_", ""]
    lines.append("| client | attempts | tokens known | tokens unknown | total tokens | exec s | failed |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for client, block in summary["by_client"].items():
        lines.append("| %s | %d | %d | %d | %d | %.2f | %d |" % (
            client, block["requests"], block["usage_known"], block["usage_unknown"],
            block["total_tokens"], block["exec_seconds"], block["failed_requests"]))
    lines += ["", "| role | requests | total tokens |", "| --- | --- | --- |"]
    for role, block in summary["by_role"].items():
        lines.append("| %s | %d | %d |" % (role, block["requests"], block["total_tokens"]))
    lines += ["", "| provider | requests | total tokens |", "| --- | --- | --- |"]
    for provider, block in summary["by_provider"].items():
        lines.append("| %s | %d | %d |" % (provider, block["requests"], block["total_tokens"]))
    totals = summary["totals"]
    lines += ["", "**Total observed tokens**: %d (input %d / output %d / cache read %d)" % (
        totals["total_tokens"], totals["input_tokens"], totals["output_tokens"],
        totals["cache_read_tokens"]), ""]
    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def build(root: str | Path, out_dir: str | Path, *, include_aggregate=True) -> dict:
    records, dropped = dedupe(scan(root, include_aggregate=include_aggregate))
    summary = aggregate(records)
    summary["duplicates_dropped"] = dropped
    out_dir = Path(out_dir)
    export_json(records, summary, out_dir / "cost_ledger.json")
    export_csv(records, out_dir / "cost_ledger.csv")
    export_markdown(summary, out_dir / "COST_LEDGER.md")
    return summary
