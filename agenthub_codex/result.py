"""Normalisation of client output into the worker adapter's parse contract.

Both transports end up as one dictionary shape, so the existing
``CliWorkerAdapter._ingest_terminal`` logic keeps working unchanged:

    {ok, reason_code, detail, session_id, model_id, text, usage,
     client_report, event_count, event_types, stop_reason}

Extra keys (``usage_detail``, ``cache``) are additive and ignored by callers
that do not know them.
"""

from __future__ import annotations

import hashlib
import json

from . import usage as usage_mod

TOOL_ITEM_TYPES = {"command_execution", "file_change", "mcp_tool_call", "web_search",
                   "reasoning", "todo_list", "collab_tool_call"}


def _error(code, detail, **extra):
    result = {
        "ok": False, "reason_code": code, "detail": detail,
        "session_id": None, "model_id": None, "text": None, "usage": None,
        "usage_detail": usage_mod.normalize(None), "client_report": None,
        "event_count": 0, "event_types": [], "stop_reason": None,
    }
    result.update(extra)
    return result


def validate_schema(document, schema):
    """Minimal JSON-Schema check for the structured-output contract."""
    if not isinstance(schema, dict):
        return True, None
    if schema.get("type") == "object":
        if not isinstance(document, dict):
            return False, "structured output is not a JSON object"
        for key in schema.get("required") or []:
            if key not in document:
                return False, "structured output missing key: %s" % key
        if schema.get("additionalProperties") is False:
            allowed = set((schema.get("properties") or {}).keys())
            extra = set(document.keys()) - allowed
            if extra:
                return False, "structured output has unexpected keys: %s" % sorted(extra)
        for key, spec in (schema.get("properties") or {}).items():
            if key not in document or not isinstance(spec, dict):
                continue
            expected = spec.get("type")
            checks = {"integer": (int,), "string": (str,), "number": (int, float),
                      "boolean": (bool,), "object": (dict,), "array": (list,)}
            if expected in checks and not isinstance(document[key], checks[expected]):
                return False, "structured output key %s is not %s" % (key, expected)
    return True, None


def parse_cli_events(events, *, model=None, effort=None, schema=None):
    """Parse ``codex exec --json`` events (live or replayed fixture)."""
    if not events:
        return _error("NO_TERMINAL_EVENT", "codex emitted no JSONL events")
    thread_id = None
    reported_model = None
    messages = []
    usage_record = None
    usage_raw = None
    terminal = False
    failures = []
    tool_types = []
    event_types = []
    for event in events:
        if not isinstance(event, dict):
            return _error("INVALID_EVENT", "event is not an object")
        if isinstance(event.get("model"), str) and event.get("model"):
            reported_model = event["model"]
        event_type = event.get("type")
        event_types.append(event_type)
        if event_type == "thread.started":
            thread_id = event.get("thread_id")
        elif event_type == "turn.completed":
            terminal = True
            usage_record = usage_mod.from_cli_event(event)
            usage_raw = event.get("usage")
        elif event_type == "turn.failed":
            failures.append(json.dumps(event.get("error") or event)[:300])
        elif event_type == "error":
            failures.append(str(event.get("message"))[:300])
        elif event_type == "item.completed":
            item = event.get("item") or {}
            item_type = item.get("type")
            if item_type == "agent_message":
                messages.append(item.get("text") or "")
            elif item_type in TOOL_ITEM_TYPES:
                tool_types.append(item_type)

    if failures and not terminal:
        return _error("CLIENT_ERROR_EVENT", failures[0][:300],
                      event_count=len(events), event_types=event_types)
    if not terminal:
        return _error("NO_TERMINAL_EVENT", "codex emitted no turn.completed event",
                      event_count=len(events), event_types=event_types)
    if not thread_id:
        return _error("SESSION_MISSING", "codex emitted no thread id",
                      event_count=len(events), event_types=event_types)
    if not messages:
        return _error("INVALID_EVENT", "codex emitted no agent_message",
                      event_count=len(events), event_types=event_types)

    text = messages[-1]
    parsed_document = None
    if isinstance(schema, dict):
        try:
            parsed_document = json.loads(text)
        except ValueError:
            return _error("OUTPUT_SCHEMA_INVALID", "final message is not JSON",
                          event_count=len(events), event_types=event_types,
                          session_id=str(thread_id))
        valid, detail = validate_schema(parsed_document, schema)
        if not valid:
            return _error("OUTPUT_SCHEMA_INVALID", detail,
                          event_count=len(events), event_types=event_types,
                          session_id=str(thread_id))

    return {
        "ok": True, "reason_code": "OK", "detail": None,
        "session_id": str(thread_id),
        "model_id": reported_model or (model if model and model != "UNKNOWN" else "UNKNOWN"),
        "text": text,
        "usage": usage_raw if isinstance(usage_raw, dict) else None,
        "usage_detail": usage_record,
        "client_report": {
            "protocol": "codex-exec-jsonl",
            "backend": "cli",
            "thread_id": str(thread_id),
            "requested_model": model or "UNKNOWN",
            "reported_model": reported_model or "UNKNOWN",
            "model_source": ("reported" if reported_model
                             else ("requested" if model and model != "UNKNOWN" else "unknown")),
            "reasoning_effort": effort or "UNKNOWN",
            "usage": usage_raw,
            "usage_normalized": usage_record,
            "tool_items": tool_types,
            "structured_output": parsed_document is not None,
            "messages": len(messages),
            "transcript_sha256": hashlib.sha256(
                json.dumps(messages, ensure_ascii=False).encode("utf-8")
            ).hexdigest(),
        },
        "event_count": len(events),
        "event_types": event_types,
        "stop_reason": "turn.completed",
    }


def from_appserver(turn_result, *, thread_id, model=None, effort=None, schema=None):
    """Map :meth:`AppServerClient.run_turn` output onto the same contract."""
    if not isinstance(turn_result, dict):
        return _error("INVALID_TURN_RESULT", "turn result is not an object")
    status = str(turn_result.get("status") or "unknown")
    text = turn_result.get("text") or ""
    if status == "interrupted":
        return _error("TURN_INTERRUPTED", "turn was interrupted", session_id=str(thread_id),
                      stop_reason="interrupted")
    if status != "completed":
        error = turn_result.get("error")
        return _error("TURN_NOT_COMPLETED",
                      str(error)[:300] if error else "turn status %s" % status,
                      session_id=str(thread_id), stop_reason=status)
    if not text.strip():
        return _error("INVALID_EVENT", "turn completed without agent text",
                      session_id=str(thread_id))
    parsed_document = None
    if isinstance(schema, dict):
        try:
            parsed_document = json.loads(text)
        except ValueError:
            return _error("OUTPUT_SCHEMA_INVALID", "final message is not JSON",
                          session_id=str(thread_id))
        valid, detail = validate_schema(parsed_document, schema)
        if not valid:
            return _error("OUTPUT_SCHEMA_INVALID", detail, session_id=str(thread_id))
    usage_raw = turn_result.get("usage") or {}
    usage_record = usage_raw if usage_raw.get("schema") else usage_mod.normalize(
        usage_raw, source="app-server")
    return {
        "ok": True, "reason_code": "OK", "detail": None,
        "session_id": str(thread_id),
        "model_id": model or "UNKNOWN",
        "text": text,
        "usage": usage_raw or None,
        "usage_detail": usage_record,
        "client_report": {
            "protocol": "codex-app-server",
            "backend": "appserver",
            "thread_id": str(thread_id),
            "turn_id": turn_result.get("turn_id"),
            "requested_model": model or "UNKNOWN",
            "reasoning_effort": effort or "UNKNOWN",
            "usage_normalized": usage_record,
            "structured_output": parsed_document is not None,
            "duration_ms": turn_result.get("duration_ms"),
        },
        "event_count": 1,
        "event_types": ["turn/completed"],
        "stop_reason": "turn/completed",
    }
