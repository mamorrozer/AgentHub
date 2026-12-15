"""Stream-JSON parsing, usage normalization and leaf-safety inspection."""

from __future__ import annotations

import json
from typing import Any

from agenthub_workers.stdio import StreamProtocolError, decode_jsonl_text

from . import leaf_guard


def _error(code, detail, **extra):
    result = {
        "ok": False, "reason_code": code, "detail": detail,
        "session_id": None, "model_id": None, "reported_models": [],
        "text": None, "usage": None, "client_report": None,
        "event_count": 0, "event_types": [], "stop_reason": None,
        "structured_output": None, "tool_uses": [], "violations": [],
    }
    result.update(extra)
    return result


def _int(value, default=0):
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _float(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def normalize_usage(result_event):
    """Map Claude Code usage + modelUsage into one stable record."""
    usage = result_event.get("usage") if isinstance(result_event.get("usage"), dict) else {}
    model_usage = result_event.get("modelUsage") if isinstance(result_event.get("modelUsage"), dict) else {}
    prompt = _int(usage.get("input_tokens"))
    completion = _int(usage.get("output_tokens"))
    cache_create = _int(usage.get("cache_creation_input_tokens"))
    cache_read = _int(usage.get("cache_read_input_tokens"))
    cost = _float(result_event.get("total_cost_usd"))
    models = {}
    for name, entry in model_usage.items():
        if not isinstance(entry, dict):
            continue
        models[name] = {
            "input_tokens": _int(entry.get("inputTokens")),
            "output_tokens": _int(entry.get("outputTokens")),
            "cache_read_input_tokens": _int(entry.get("cacheReadInputTokens")),
            "cache_creation_input_tokens": _int(entry.get("cacheCreationInputTokens")),
            "cost_usd": _float(entry.get("costUSD")),
            "context_window": _int(entry.get("contextWindow")) or None,
            "max_output_tokens": _int(entry.get("maxOutputTokens")) or None,
        }
        if cost is None and models[name]["cost_usd"] is not None:
            cost = float(cost or 0.0) + models[name]["cost_usd"]
    record = {
        "source": "result.usage",
        "input_tokens": prompt,
        "output_tokens": completion,
        "cache_creation_input_tokens": cache_create,
        "cache_read_input_tokens": cache_read,
        "total_tokens": prompt + completion,
        "cost_usd": cost,
        "num_turns": _int(result_event.get("num_turns")) or None,
        "duration_ms": _int(result_event.get("duration_ms")) or None,
        "duration_api_ms": _int(result_event.get("duration_api_ms")) or None,
        "models": models,
    }
    if not any(value for key, value in record.items()
               if key in {"input_tokens", "output_tokens", "cache_creation_input_tokens",
                          "cache_read_input_tokens"}) and not models:
        return None
    return record


def _content_blocks(message):
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                yield block
    elif isinstance(content, str):
        yield {"type": "text", "text": content}


_SUBTYPE_REASON = {
    "error_max_turns": "MAX_TURNS_EXCEEDED",
    "error_during_execution": "CLIENT_ERROR_EVENT",
    "error_max_budget_usd": "CLIENT_BUDGET_EXCEEDED",
    "error_max_structured_output_retries": "OUTPUT_SCHEMA_INVALID",
}


def parse_stream(stdout_text, stderr_text, exit_code, task, *, config,
                 work_dir, discovery=None):
    """Parse a complete stream-json transcript into the adapter result shape."""
    requested_model = str(config.get("model") or "")
    expected_session = task.get("session_id")
    session = config.get("session") or {}
    fork = session.get("fork_on_resume") is True

    try:
        events = decode_jsonl_text(stdout_text or "")
    except StreamProtocolError as exc:
        return _error(exc.code, exc.detail)

    if not events:
        return _error("NO_TERMINAL_EVENT", "client emitted no stream events")

    session_ids = []
    reported_models = []
    messages = []
    tool_uses = []
    permission_denials = []
    denied_write = []
    init_tools = None
    init_mcp = None
    terminal = None
    stream_deltas = 0
    assistant_events = 0
    error_events = []
    event_types = []

    for event in events:
        event_type = event.get("type")
        event_types.append(event_type)
        if isinstance(event.get("session_id"), str) and event["session_id"]:
            session_ids.append(event["session_id"])
        if isinstance(event.get("model"), str) and event["model"]:
            reported_models.append(event["model"])

        if event_type == "system" and event.get("subtype") == "init":
            init_tools = event.get("tools") if isinstance(event.get("tools"), list) else None
            init_mcp = event.get("mcp_servers") if isinstance(event.get("mcp_servers"), list) else None
            if isinstance(event.get("model"), str) and event["model"]:
                reported_models.append(event["model"])
        elif event_type == "assistant":
            assistant_events += 1
            message = event.get("message") if isinstance(event.get("message"), dict) else {}
            if isinstance(message.get("model"), str) and message["model"]:
                reported_models.append(message["model"])
            for block in _content_blocks(message):
                if block.get("type") == "text" and isinstance(block.get("text"), str):
                    messages.append(block["text"])
                elif block.get("type") == "tool_use":
                    tool_uses.append({"type": "tool_use", "id": block.get("id"),
                                      "name": block.get("name"),
                                      "input": block.get("input") or {}})
        elif event_type == "stream_event":
            delta = (event.get("event") or {}).get("delta") if isinstance(event.get("event"), dict) else None
            if isinstance(delta, dict) and delta.get("type") == "text_delta":
                stream_deltas += 1
        elif event_type == "result":
            terminal = event
            for denial in (event.get("permission_denials") or []):
                if isinstance(denial, dict):
                    permission_denials.append({
                        "tool_name": denial.get("tool_name"),
                        "tool_use_id": denial.get("tool_use_id"),
                    })
                    if str(denial.get("tool_name") or "") in {"Write", "Edit", "NotebookEdit"}:
                        denied_write.append(denial)
            if isinstance(event.get("modelUsage"), dict):
                reported_models.extend(str(name) for name in event["modelUsage"])
        elif event_type == "error":
            error_events.append(str(event.get("message") or event)[:300])

    if terminal is None:
        detail = error_events[0] if error_events else "client emitted no result event"
        return _error("NO_TERMINAL_EVENT", detail,
                      event_count=len(events), event_types=event_types,
                      tool_uses=tool_uses)

    subtype = str(terminal.get("subtype") or "")
    is_error = terminal.get("is_error") is True
    if subtype and subtype != "success":
        code = _SUBTYPE_REASON.get(subtype, "CLIENT_ERROR_EVENT")
        return _error(code, "result subtype %s" % subtype,
                      event_count=len(events), event_types=event_types,
                      tool_uses=tool_uses, session_id=_last_session(session_ids),
                      usage=normalize_usage(terminal))
    if is_error:
        return _error("CLIENT_ERROR_EVENT",
                      str(terminal.get("result") or "client reported is_error")[:300],
                      event_count=len(events), event_types=event_types,
                      tool_uses=tool_uses, session_id=_last_session(session_ids),
                      usage=normalize_usage(terminal))

    if init_mcp:
        return _error("LEAF_MCP_REFUSED",
                      "client initialized MCP servers despite strict empty config: %s" % init_mcp,
                      event_count=len(events), event_types=event_types,
                      tool_uses=tool_uses)

    session_id = _last_session(session_ids)
    if not session_id:
        return _error("SESSION_MISSING", "client emitted no session id",
                      event_count=len(events), event_types=event_types)
    if expected_session and not fork and str(expected_session) != session_id:
        return _error("SESSION_MISMATCH",
                      "requested session %s but client reported %s" % (expected_session, session_id),
                      event_count=len(events), event_types=event_types,
                      session_id=session_id, tool_uses=tool_uses)

    unique_models = sorted({name for name in reported_models if name})
    if not unique_models:
        return _error("MODEL_REPORTED_MISSING",
                      "client did not report a served model for an explicit model request",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id, tool_uses=tool_uses)
    aliases = {str(name) for name in (config.get("model_aliases") or []) if name}
    if requested_model and any(name != requested_model and name not in aliases
                               for name in unique_models):
        return _error("MODEL_MISMATCH",
                      "requested %s but client reported %s" % (requested_model, unique_models),
                      event_count=len(events), event_types=event_types,
                      session_id=session_id, tool_uses=tool_uses,
                      reported_models=unique_models)

    violations = leaf_guard.inspect_tool_events(
        tool_uses, work_dir=work_dir, config=config)
    if denied_write:
        violations.append({"code": "PERMISSION_DENIED",
                           "tool": denied_write[0].get("tool_name"),
                           "detail": "client denied its own write permission"})
    if violations:
        return _error(violations[0]["code"], violations[0].get("detail") or "leaf guard violation",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id, tool_uses=tool_uses,
                      violations=violations)

    text = terminal.get("result") if isinstance(terminal.get("result"), str) else None
    if text is None:
        text = "\n".join(messages).strip()
    structured = terminal.get("structured_output") if isinstance(
        terminal.get("structured_output"), dict) else None
    if not text and structured is None:
        return _error("EMPTY_RESULT", "client produced no final text",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id, tool_uses=tool_uses)

    schema = config.get("output_schema")
    if isinstance(schema, dict):
        if structured is None:
            try:
                structured = json.loads(text)
            except ValueError:
                return _error("OUTPUT_SCHEMA_INVALID", "final message is not JSON",
                              event_count=len(events), event_types=event_types,
                              session_id=session_id, tool_uses=tool_uses)
        from agenthub_workers.adapters.codex import validate_schema
        valid, detail = validate_schema(structured, schema)
        if not valid:
            return _error("OUTPUT_SCHEMA_INVALID", detail,
                          event_count=len(events), event_types=event_types,
                          session_id=session_id, tool_uses=tool_uses)
    elif config.get("require_structured_output") is True and structured is None:
        return _error("OUTPUT_SCHEMA_INVALID", "structured output was required but absent",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id, tool_uses=tool_uses)

    usage = normalize_usage(terminal)
    client_report = {
        "protocol": "claude-code-stream-json",
        "session_id": session_id,
        "requested_model": requested_model or "UNKNOWN",
        "reported_model": unique_models[0] if unique_models else "UNKNOWN",
        "reported_models": unique_models,
        "usage": usage,
        "num_turns": _int(terminal.get("num_turns")) or None,
        "duration_ms": _int(terminal.get("duration_ms")) or None,
        "total_cost_usd": _float(terminal.get("total_cost_usd")),
        "tool_names": sorted({str(item.get("name")) for item in tool_uses}),
        "tool_calls": len(tool_uses),
        "assistant_events": assistant_events,
        "stream_deltas": stream_deltas,
        "permission_denials": permission_denials,
        "init_tools": init_tools or [],
        "init_mcp_servers": init_mcp or [],
        "structured_output": structured is not None,
        "stop_reason": subtype or "success",
        "event_types": event_types,
        "exit_code": exit_code,
    }
    return {
        "ok": True, "reason_code": "OK", "detail": None,
        "session_id": session_id, "model_id": unique_models[0],
        "reported_models": unique_models, "text": text, "usage": usage,
        "client_report": client_report, "event_count": len(events),
        "event_types": event_types, "stop_reason": subtype or "success",
        "structured_output": structured, "tool_uses": tool_uses, "violations": [],
    }


def _last_session(values):
    for value in reversed(values):
        if value:
            return str(value)
    return None


def scan_progress(stdout_text):
    """Cheap incremental summary for RUNNING polls (never raises)."""
    if not stdout_text:
        return {"events": 0, "last_event": None, "last_tool": None,
                "assistant_messages": 0, "tool_calls": 0, "terminal": False}
    events = 0
    last_event = None
    last_tool = None
    assistant = 0
    tool_calls = 0
    terminal = False
    for line in stdout_text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        events += 1
        last_event = event.get("type")
        if last_event == "assistant":
            assistant += 1
            message = event.get("message") if isinstance(event.get("message"), dict) else {}
            for block in _content_blocks(message):
                if block.get("type") == "tool_use":
                    tool_calls += 1
                    last_tool = block.get("name")
        elif last_event == "result":
            terminal = True
    return {"events": events, "last_event": last_event, "last_tool": last_tool,
            "assistant_messages": assistant, "tool_calls": tool_calls,
            "terminal": terminal}
