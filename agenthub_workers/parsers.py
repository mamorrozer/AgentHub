"""Strict event parsers for OpenCode JSONL and Doubao CLI JSON.

These parsers classify client output only.  They never turn a client-reported
success into RESULT_READY; artifact verification is a separate operation.
"""

from __future__ import annotations

import json
from pathlib import Path

from .stdio import JsonlDecoder, StreamProtocolError, decode_jsonl_text, extract_json_objects


def _error(code, detail, **extra):
    result = {
        "ok": False, "reason_code": code, "detail": detail,
        "session_id": None, "model_id": None, "text": None, "usage": None,
        "client_report": None, "event_count": extra.pop("event_count", 0),
        "event_types": extra.pop("event_types", []),
        "stop_reason": None,
    }
    result.update(extra)
    return result


def parse_opencode_stream(stdout_text, *, expected_session=None, expected_model=None):
    event_types = []
    try:
        events = decode_jsonl_text(stdout_text)
    except StreamProtocolError as exc:
        return _error(exc.code, exc.detail, event_types=event_types)
    if not events:
        return _error("NO_TERMINAL_EVENT", "stdout contained no OpenCode events",
                      event_types=event_types)

    sessions = set()
    models = set()
    texts = []
    usage = None
    terminal = False
    stop_reason = None
    for event in events:
        event_type = event.get("type")
        event_types.append(event_type)
        session = event.get("sessionID") or event.get("sessionId") or event.get("session_id")
        if session:
            sessions.add(str(session))
        part = event.get("part")
        if not isinstance(part, dict):
            part = {}
        part_type = part.get("type")
        if part_type in {"tool", "tool_call", "tool-invocation"} or event_type in {"tool", "tool_call"}:
            return _error("UNEXPECTED_TOOL_EVENT", "OpenCode emitted a tool event",
                          event_count=len(events), event_types=event_types)
        if event_type == "error" or part_type == "error":
            return _error("CLIENT_ERROR_EVENT", "OpenCode emitted an error event",
                          event_count=len(events), event_types=event_types)
        model = part.get("model") or part.get("modelID") or part.get("model_id")
        if model:
            models.add(str(model))
        if event_type == "text":
            text = part.get("text")
            if not isinstance(text, str):
                return _error("INVALID_EVENT", "OpenCode text event has no string part.text",
                              event_count=len(events), event_types=event_types)
            texts.append(text)
        if event_type == "step_finish":
            terminal = True
            stop_reason = part.get("reason")
            if stop_reason in {"stop", "end_turn"}:
                pass
            elif stop_reason in {"error", "failed"}:
                return _error("CLIENT_ERROR_EVENT", "OpenCode step finished with error",
                              event_count=len(events), event_types=event_types)
            elif stop_reason in {"tool-calls", "tool_calls"}:
                return _error("UNEXPECTED_TOOL_EVENT", "OpenCode step finished after tool calls",
                              event_count=len(events), event_types=event_types)
            else:
                return _error("NO_TERMINAL_EVENT", "OpenCode step_finish lacks a terminal reason",
                              event_count=len(events), event_types=event_types)
        tokens = part.get("tokens") or event.get("usage")
        if isinstance(tokens, dict):
            usage = tokens

    if len(sessions) > 1:
        return _error("SESSION_MISMATCH", "OpenCode reported multiple session IDs",
                      event_count=len(events), event_types=event_types)
    if not sessions:
        return _error("SESSION_MISSING", "OpenCode emitted no session ID",
                      event_count=len(events), event_types=event_types)
    session_id = next(iter(sessions))
    if expected_session is not None and session_id != str(expected_session):
        return _error("SESSION_MISMATCH", "session ID differs from the prepared session",
                      event_count=len(events), event_types=event_types)
    if expected_model is not None:
        if not models:
            return _error("MODEL_MISMATCH", "OpenCode emitted no model identifier",
                          event_count=len(events), event_types=event_types)
        if models != {str(expected_model)}:
            return _error("MODEL_MISMATCH", "OpenCode model differs from the configured model",
                          event_count=len(events), event_types=event_types)
    if not terminal:
        return _error("NO_TERMINAL_EVENT", "OpenCode emitted no step_finish terminal event",
                      event_count=len(events), event_types=event_types)
    text = "".join(texts)
    if not text:
        return _error("INVALID_EVENT", "OpenCode emitted no text events",
                      event_count=len(events), event_types=event_types)
    return {
        "ok": True,
        "reason_code": "OK",
        "detail": None,
        "session_id": session_id,
        "model_id": next(iter(models)) if len(models) == 1 else None,
        "text": text,
        "usage": usage,
        "client_report": {
            "protocol": "opencode-jsonl",
            "stop_reason": stop_reason,
            "usage": usage,
            "text": text,
        },
        "event_count": len(events),
        "event_types": event_types,
        "stop_reason": stop_reason,
    }


def parse_doubao_stdout(stdout_text, *, expected_session=None, expected_model=None,
                        expected_task_id=None, allow_file_tools=False, expected_cwd=None):
    """Optional post-hoc inspection of a reported artifact write. Never runs tools."""
    objects = list(extract_json_objects(stdout_text or ""))
    if not objects:
        return _error("INVALID_JSON", "Doubao stdout contained no JSON object")
    results = [obj for obj in objects if obj.get("type") == "result"]
    if len(results) > 1:
        return _error("INVALID_EVENT", "Doubao emitted multiple terminal result objects")
    if not results:
        return _error("NO_TERMINAL_EVENT", "Doubao emitted no result object")
    final = results[0]
    subtype = final.get("subtype")
    if subtype not in {"success", None}:
        return _error("CLIENT_ERROR_EVENT", "Doubao subtype is not success")
    if final.get("is_error") is not False:
        return _error("CLIENT_ERROR_EVENT", "Doubao is_error is not false")
    session = final.get("session_id") or final.get("sessionId") or final.get("conversationId")
    if not session:
        return _error("SESSION_MISSING", "Doubao result has no session ID")
    session = str(session)
    if expected_session is not None and session != str(expected_session):
        return _error("SESSION_MISMATCH", "session ID differs from the prepared session")
    reports = [final[key] for key in ("tool_calls", "toolCalls")
               if final.get(key) not in (None, [], {})]
    tool_calls = reports[0] if reports else []
    if reports:
        if (allow_file_tools is not True or len(reports) != 1
                or not isinstance(tool_calls, list) or len(tool_calls) != 1):
            return _error("UNEXPECTED_TOOL_EVENT", "Doubao emitted tool calls")
        call = tool_calls[0]
        if not isinstance(call, dict) or call.get("name") != "Write":
            return _error("UNEXPECTED_TOOL_EVENT", "Only an artifact Write may be reported")
        args = call.get("input")
        raw = args.get("file_path") if isinstance(args, dict) else None
        try:
            root = Path(expected_cwd)
            target = Path(raw)
            if not root.is_absolute() or not root.is_dir() or not target.is_absolute():
                raise ValueError
            root = root.resolve(strict=True)
            expected = root / "outputs" / "artifact.json"
            if ".." in target.parts or target != expected or target.resolve() != expected:
                raise ValueError
        except (TypeError, ValueError, OSError, RuntimeError):
            return _error("TOOL_SCOPE_VIOLATION", "Expected a write to outputs/artifact.json")
    payload = final.get("result")
    if isinstance(payload, dict):
        text = payload.get("content")
        if text is None:
            text = payload.get("text")
        nested_task = payload.get("task_id")
    else:
        text = payload if isinstance(payload, str) else None
        nested_task = None
    if isinstance(text, dict):
        nested_task = text.get("task_id", nested_task)
        text = json.dumps(text, ensure_ascii=False, sort_keys=True)
    if nested_task is not None and expected_task_id is not None and nested_task != expected_task_id:
        return _error("CLIENT_RESULT_TASK_MISMATCH", "Doubao result task_id differs")
    if not isinstance(text, str) or not text:
        return _error("INVALID_EVENT", "Doubao result has no text content")
    usage = final.get("usage")
    return {
        "ok": True,
        "reason_code": "OK",
        "detail": None,
        "session_id": session,
        "model_id": final.get("model") or expected_model,
        "text": text,
        "usage": usage if isinstance(usage, dict) else None,
        "client_report": {
            "protocol": "doubao-json",
            **({"tool_calls": tool_calls} if reports else {}),
            "subtype": subtype,
            "is_error": final.get("is_error"),
            "duration_ms": final.get("duration_ms"),
            "usage": usage,
            "text": text,
        },
        "event_count": len(objects),
        "event_types": ["result"],
        "stop_reason": "result",
    }


class AcpCodec:
    """TEST_ONLY NDJSON JSON-RPC codec.

    It proves framing and request correlation against a synthetic fixture.  It
    does not prove that a real WorkBuddy ACP server exists or accepts
    ``initialize``.
    """

    def __init__(self):
        self.decoder = JsonlDecoder()
        self.next_id = 1

    def request(self, method, params=None, request_id=None):
        request_id = self.next_id if request_id is None else request_id
        self.next_id = max(self.next_id, int(request_id) + 1)
        return json.dumps({
            "jsonrpc": "2.0", "id": request_id, "method": method,
            "params": params or {},
        }, ensure_ascii=False, separators=(",", ":")) + "\n"

    def receive(self, chunk):
        messages = self.decoder.feed(chunk)
        for message in messages:
            if message.get("jsonrpc") != "2.0":
                raise StreamProtocolError("INVALID_EVENT", "ACP frame is not JSON-RPC 2.0")
        return messages


def validate_acp_initialize(response):
    """Classify a synthetic initialize response; real=false always here."""
    if not isinstance(response, dict) or response.get("jsonrpc") != "2.0":
        return {"ok": False, "reason_code": "INVALID_EVENT", "real": False}
    if response.get("error") is not None:
        return {"ok": False, "reason_code": "CLIENT_ERROR_EVENT", "real": False}
    result = response.get("result")
    if not isinstance(result, dict):
        return {"ok": False, "reason_code": "INVALID_EVENT", "real": False}
    server = result.get("serverInfo") or {}
    name = str(server.get("name") or "")
    return {
        "ok": bool(result.get("protocolVersion")) and isinstance(server, dict),
        "reason_code": "OK" if result.get("protocolVersion") else "INVALID_EVENT",
        "real": False,
        "synthetic": name.startswith("synthetic"),
        "server_name": name,
        "protocol_version": result.get("protocolVersion"),
        "capabilities": result.get("capabilities"),
    }
