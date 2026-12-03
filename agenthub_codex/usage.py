"""Token-usage normalisation, including cached input.

Two transports report usage differently:

* CLI: ``turn.completed.usage`` = snake_case, flat
  (``input_tokens``, ``cached_input_tokens``, ``cache_write_input_tokens``,
  ``output_tokens``, ``reasoning_output_tokens``).
* App server: ``thread/tokenUsage/updated`` = camelCase, nested under
  ``tokenUsage.last`` / ``tokenUsage.total``.

Both are normalised here into one record so the cost ledger has a single
shape.  Cached input is kept separate rather than folded into input, because
cached tokens are usually priced differently; folding would silently
overcharge every resumed turn, which is exactly the historical problem of
repeatedly re-sending large context.
"""

from __future__ import annotations

SCHEMA = "agenthub.codex.usage/1"

_ALIASES = {
    "input_tokens": ("input_tokens", "inputTokens", "prompt_tokens", "promptTokens"),
    "cached_input_tokens": ("cached_input_tokens", "cachedInputTokens",
                            "cache_read_input_tokens", "cacheReadInputTokens"),
    "cache_write_input_tokens": ("cache_write_input_tokens", "cacheWriteInputTokens",
                                 "cache_creation_input_tokens"),
    "output_tokens": ("output_tokens", "outputTokens", "completion_tokens",
                      "completionTokens"),
    "reasoning_output_tokens": ("reasoning_output_tokens", "reasoningOutputTokens"),
    "total_tokens": ("total_tokens", "totalTokens"),
}


def _pick(raw, field):
    for name in _ALIASES[field]:
        if name in raw:
            return raw[name]
    return None


def _as_int(value):
    if value is None:
        return None, None
    if isinstance(value, bool) or not isinstance(value, int):
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        else:
            return None, "USAGE_FIELD_NOT_INTEGER"
    if value < 0:
        return None, "USAGE_FIELD_NEGATIVE"
    return value, None


def normalize(raw, *, source="unknown"):
    """Return one normalised usage record.  Invalid input is flagged, not guessed."""
    record = {
        "schema": SCHEMA,
        "source": source,
        "valid": raw is not None,
        "reasons": [],
        "input_tokens": None,
        "cached_input_tokens": None,
        "cache_write_input_tokens": None,
        "output_tokens": None,
        "reasoning_output_tokens": None,
        "billable_input_tokens": None,
        "total_tokens": None,
        "cache_hit_ratio": None,
        "unit": "tokens",
    }
    if raw is None:
        record["reasons"].append("USAGE_MISSING")
        return record
    if not isinstance(raw, dict):
        record["valid"] = False
        record["reasons"].append("USAGE_NOT_AN_OBJECT")
        return record

    for field in ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                  "output_tokens", "reasoning_output_tokens", "total_tokens"):
        value, error = _as_int(_pick(raw, field))
        if error:
            record["reasons"].append(error)
            record["valid"] = False
        record[field] = value

    if record["cached_input_tokens"] is not None and record["input_tokens"] is not None:
        if record["cached_input_tokens"] > record["input_tokens"]:
            record["reasons"].append("USAGE_CACHED_EXCEEDS_INPUT")
            record["valid"] = False
        else:
            record["billable_input_tokens"] = (
                record["input_tokens"] - record["cached_input_tokens"]
            )
            if record["input_tokens"]:
                record["cache_hit_ratio"] = round(
                    record["cached_input_tokens"] / record["input_tokens"], 6
                )
    if record["total_tokens"] is None and record["input_tokens"] is not None \
            and record["output_tokens"] is not None:
        record["total_tokens"] = record["input_tokens"] + record["output_tokens"]
    return record


def from_cli_event(event):
    """``turn.completed`` event -> usage record."""
    if not isinstance(event, dict):
        return normalize(None, source="cli")
    return normalize(event.get("usage"), source="cli")


def from_appserver_notification(params):
    """``thread/tokenUsage/updated`` params -> usage record (``total`` breakdown)."""
    if not isinstance(params, dict):
        return normalize(None, source="app-server")
    usage = params.get("tokenUsage") or {}
    breakdown = usage.get("total") if isinstance(usage.get("total"), dict) else usage.get("last")
    record = normalize(breakdown, source="app-server")
    record["model_context_window"] = usage.get("modelContextWindow")
    record["thread_id"] = params.get("threadId")
    record["turn_id"] = params.get("turnId")
    return record


def merge(records):
    """Sum several usage records (multi-turn session or retry accounting)."""
    totals = {
        "input_tokens": 0, "cached_input_tokens": 0, "cache_write_input_tokens": 0,
        "output_tokens": 0, "reasoning_output_tokens": 0,
    }
    seen = 0
    for record in records or []:
        if not isinstance(record, dict) or not record.get("valid"):
            continue
        seen += 1
        for field in totals:
            totals[field] += int(record.get(field) or 0)
    merged = normalize(totals, source="merged")
    merged["turns"] = seen
    return merged
