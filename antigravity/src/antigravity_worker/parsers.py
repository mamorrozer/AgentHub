# -*- coding: utf-8 -*-
"""Structured output & error parsers for Antigravity native CLI v1.5.x, agentapi, and ConversationService.

Important invariants
--------------------
* Never conflates ``requested_model`` with ``reported_model``; if the CLI does
  not report an actual runtime model, ``reported_model`` MUST be ``"unknown"``.
* Classifies quota exhaustion (``QUOTA_EXHAUSTED``), auth errors
  (``UNAUTHENTICATED``), invalid models (``MODEL_INVALID``), and cancellation
  (``CANCELLED``) deterministically without enabling retries or paid overages.
* Independent artifact SHA-256 + schema verification remains mandatory before
  any attempt can reach ``RESULT_READY``.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from antigravity_worker import bootstrap  # noqa: F401
from agenthub_workers.stdio import (
    StreamProtocolError,
    decode_jsonl_text,
    extract_json_objects,
    strict_json_loads,
)

from .routing import build_model_telemetry

_ELIGIBILITY_PATTERNS = re.compile(
    r"(?i)(not eligible|account eligibility|ineligible|entitlement|"
    r"region not supported|access denied for this account|account not authorized)"
)
_QUOTA_PATTERNS = re.compile(
    r"(?i)(quota|rate[\s_-]*limit|resource[\s_-]*exhausted|too many requests|"
    r"usage limit|limit reached|credits? exhausted|insufficient credits|\b429\b)"
)
_AUTH_PATTERNS = re.compile(
    r"(?i)(authentication required|unauthenticated|not logged in|"
    r"login required|invalid csrf|unauthorized|\b401\b)"
)
_MODEL_PATTERNS = re.compile(
    r"(?i)(invalid model selection|not recognized as a known model|"
    r"model .* not found|unsupported model)"
)
_HEADLESS_MCP_DENY_PATTERNS = re.compile(
    r'(?i)(required the "?mcp"? permission|headless mode cannot prompt|auto-denied|mcp_[^\s]*.*denied)'
)

_ALLOWED_FILE_TOOLS = frozenset({
    "write_to_file",
    "write_file",
    "replace_file_content",
    "multi_replace_file_content",
    "edit_file",
    "view_file",
    "read_file",
    "list_dir",
    "find_by_name",
    "grep_search",
    "Write",
    "Edit",
    "Read",
})


def classify_cli_error(
    error_text: str | None = None,
    stderr_text: str | None = None,
    *,
    status: str | None = None,
    exit_code: int | None = None,
) -> tuple[str, str]:
    """Classify CLI error messages into canonical AgentHub reason codes."""
    combined = " | ".join(part.strip() for part in (error_text or "", stderr_text or "") if part and part.strip())
    norm_status = str(status or "").strip().upper()
    if norm_status in {"CANCELED", "CANCELLED", "INTERRUPTED"}:
        return "CANCELLED", combined or f"CLI reported status={norm_status}"
    if _ELIGIBILITY_PATTERNS.search(combined):
        return "ACCOUNT_ELIGIBILITY_DENIED", combined or "Antigravity account eligibility denied (non-retryable)"
    if _QUOTA_PATTERNS.search(combined):
        return "QUOTA_EXHAUSTED", combined or "Antigravity quota or rate limit exceeded"
    if _AUTH_PATTERNS.search(combined):
        return "UNAUTHENTICATED", combined or "Antigravity authentication required"
    if _MODEL_PATTERNS.search(combined):
        return "MODEL_INVALID", combined or "Invalid Antigravity model selection"
    if _HEADLESS_MCP_DENY_PATTERNS.search(combined):
        return "HEADLESS_TOOL_PERMISSION_DENIED", combined
    if combined:
        return "CLIENT_ERROR_EVENT", combined
    if exit_code not in (None, 0):
        return "PROCESS_EXITED_NONZERO", f"client exit code {exit_code}"
    return "CLIENT_ERROR_EVENT", "Antigravity CLI reported error"


def _error(
    code: str,
    detail: str,
    *,
    requested_model: str | None = None,
    reported_model: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    tel = build_model_telemetry(requested_model, reported_model)
    result: dict[str, Any] = {
        "ok": False,
        "reason_code": code,
        "detail": detail,
        "session_id": None,
        "requested_model": tel["requested_model"],
        "reported_model": tel["reported_model"],
        "model_id": tel["reported_model"],
        "model_telemetry": tel,
        "text": None,
        "usage": None,
        "structured_output": None,
        "num_turns": None,
        "client_report": None,
        "event_count": extra.pop("event_count", 0),
        "event_types": extra.pop("event_types", []),
        "stop_reason": None,
    }
    result.update(extra)
    return result


def _extract_touched_path(args: Any) -> str | None:
    if not isinstance(args, dict):
        return None
    for key in (
        "TargetFile",
        "target_file",
        "AbsolutePath",
        "absolute_path",
        "Path",
        "path",
        "file_path",
        "SearchPath",
        "DirectoryPath",
    ):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _validate_tool_calls(
    tool_calls: Any,
    *,
    allow_file_tools: bool,
    allow_mcp_tools: bool,
    expected_cwd: str | None,
) -> tuple[bool, str | None, str | None, list[dict[str, Any]]]:
    if tool_calls in (None, [], {}):
        return True, None, None, []
    if not isinstance(tool_calls, list):
        return False, "UNEXPECTED_TOOL_EVENT", "invalid tool calls payload", []
    root = Path(expected_cwd).resolve() if expected_cwd else None
    mcp_cache_root = (Path.home() / ".gemini" / "antigravity-cli" / "mcp").resolve()
    report: list[dict[str, Any]] = []
    for call in tool_calls:
        if not isinstance(call, dict):
            return False, "UNEXPECTED_TOOL_EVENT", "invalid tool call record", []
        name = str(call.get("name") or call.get("tool_name") or call.get("tool") or "")
        args = call.get("args") or call.get("input") or call.get("arguments") or {}
        is_mcp = name == "call_mcp_tool" or name.startswith("mcp__") or name.startswith("mcp:") or bool(call.get("is_mcp"))
        if is_mcp:
            if not allow_mcp_tools:
                return False, "UNEXPECTED_TOOL_EVENT", f"MCP tool disallowed in strict profile: {name}", []
            report.append({
                "name": name,
                "server": args.get("ServerName") if isinstance(args, dict) else None,
                "tool": args.get("ToolName") if isinstance(args, dict) else None,
                "path": None,
                "mcp": True,
            })
            continue
        if not allow_file_tools:
            return False, "UNEXPECTED_TOOL_EVENT", "Antigravity CLI emitted tool calls in strict text-only mode", []
        if name not in _ALLOWED_FILE_TOOLS:
            return False, "UNEXPECTED_TOOL_EVENT", f"tool outside scoped profile: {name}", []
        touched = _extract_touched_path(args)
        if touched and root is not None:
            try:
                cand = Path(touched)
                resolved = cand.resolve() if cand.is_absolute() else (root / cand).resolve()
            except OSError:
                return False, "TOOL_SCOPE_VIOLATION", "tool path cannot be resolved", []
            is_agy_mcp_schema_read = (
                allow_mcp_tools
                and name in {"read_file", "view_file", "Read"}
                and resolved.is_relative_to(mcp_cache_root)
                and resolved.suffix.lower() == ".json"
            )
            if not resolved.is_relative_to(root) and not is_agy_mcp_schema_read:
                return False, "TOOL_SCOPE_VIOLATION", f"tool path escapes prepared work directory: {touched}", []
        report.append({"name": name, "path": touched})
    return True, None, None, report


def parse_agy_stream_json(
    stdout_text: str,
    *,
    expected_session: str | None = None,
    expected_model: str | None = None,
    requested_model: str | None = None,
    expected_task_id: str | None = None,
    allow_file_tools: bool = False,
    allow_mcp_tools: bool = False,
    expected_cwd: str | None = None,
    allow_tier_fallback: bool = False,
    require_reported_model: bool = False,
    stderr_text: str = "",
) -> dict[str, Any]:
    """Parse real ``agy.exe --output-format stream-json`` (or synthetic NDJSON)."""
    req_model = requested_model or expected_model
    event_types: list[str] = []
    try:
        events = decode_jsonl_text(stdout_text or "")
    except StreamProtocolError as exc:
        return _error(exc.code, exc.detail, requested_model=req_model, event_types=event_types)
    if not events:
        if stderr_text.strip():
            code, detail = classify_cli_error(None, stderr_text)
            return _error(code, detail, requested_model=req_model, event_types=event_types)
        return _error("NO_TERMINAL_EVENT", "Antigravity stream-json contained no events", requested_model=req_model, event_types=event_types)

    sessions: set[str] = set()
    reported_models: set[str] = set()
    texts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    usage: dict[str, Any] | None = None
    terminal = False
    stop_reason: str | None = None
    structured_output: Any = None
    num_turns: int | None = None
    init_meta: dict[str, Any] | None = None

    for raw_event in events:
        # Real agy v1.5.x wraps payload in {"event": "<kind>", "<kind>": {...}}
        etype = str(raw_event.get("event") or raw_event.get("type") or "")
        event_types.append(etype)
        payload = raw_event.get(etype) if isinstance(raw_event.get(etype), dict) else raw_event

        sid = (
            raw_event.get("conversation_id")
            or raw_event.get("conversationId")
            or payload.get("conversation_id")
            or payload.get("conversationId")
            or raw_event.get("session_id")
            or payload.get("session_id")
        )
        if sid:
            sessions.add(str(sid))

        mid = (
            raw_event.get("model")
            or raw_event.get("model_id")
            or payload.get("model")
            or payload.get("model_id")
            or payload.get("modelId")
        )
        if isinstance(mid, str) and mid.strip():
            reported_models.add(mid.strip())

        if etype == "init":
            init_meta = {
                "cwd": payload.get("cwd"),
                "permission_mode": payload.get("permission_mode"),
                "tools_count": len(payload.get("tools") or []) if isinstance(payload.get("tools"), list) else None,
            }
            continue

        if etype == "error" or raw_event.get("is_error") is True or payload.get("is_error") is True:
            err_msg = payload.get("message") or payload.get("error") or raw_event.get("message") or raw_event.get("error")
            code, detail = classify_cli_error(str(err_msg or ""), stderr_text)
            rep = sorted(reported_models)[-1] if reported_models else None
            return _error(code, detail, requested_model=req_model, reported_model=rep,
                          event_count=len(events), event_types=event_types)

        if etype == "step_update":
            step_type = str(payload.get("step_type") or "")
            step_state = str(payload.get("state") or "")
            if isinstance(payload.get("usage"), dict):
                usage = payload["usage"]
            if step_type == "tool" and step_state == "DONE":
                tinfo = payload.get("tool_info") if isinstance(payload.get("tool_info"), dict) else {}
                tool_calls.append({
                    "name": payload.get("tool_name") or tinfo.get("name"),
                    "args": tinfo.get("arguments") or tinfo.get("parameters") or tinfo.get("args") or tinfo.get("input") or {},
                    "is_mcp": bool(tinfo.get("mcp_server") or tinfo.get("server")),
                })
            delta = payload.get("text_delta")
            if isinstance(delta, str) and delta:
                texts.append(delta)
            continue

        if etype in {"tool_call", "tool_use", "tool"}:
            tool_calls.append(payload)
            continue

        if etype in {"text", "text_delta", "message"}:
            chunk = payload.get("text")
            if chunk is None:
                chunk = payload.get("delta") or payload.get("content")
            if not isinstance(chunk, str):
                return _error("INVALID_EVENT", f"event {etype!r} missing string text",
                              requested_model=req_model, event_count=len(events), event_types=event_types)
            texts.append(chunk)
            continue

        if isinstance(payload.get("usage"), dict):
            usage = payload["usage"]

        if etype in {"result", "done", "step_finish", "complete"}:
            terminal = True
            res_status = str(payload.get("status") or raw_event.get("status") or "").strip().upper()
            stop_reason = str(payload.get("stop_reason") or payload.get("reason") or res_status or etype)
            if isinstance(payload.get("num_turns"), int):
                num_turns = payload["num_turns"]
            if "structured_output" in payload:
                structured_output = payload["structured_output"]

            if res_status in {"ERROR", "FAILED", "CANCELED", "CANCELLED", "INTERRUPTED", "INVALID"} or stop_reason in {"error", "failed"}:
                err_msg = payload.get("error") or raw_event.get("error") or payload.get("message")
                code, detail = classify_cli_error(str(err_msg or ""), stderr_text, status=res_status)
                rep = sorted(reported_models)[-1] if reported_models else None
                return _error(code, detail, requested_model=req_model, reported_model=rep,
                              session_id=next(iter(sessions)) if len(sessions) == 1 else None,
                              event_count=len(events), event_types=event_types, stop_reason=stop_reason)

            if isinstance(payload.get("response"), str) and payload["response"] and not texts:
                texts.append(payload["response"])
            elif isinstance(payload.get("result"), dict):
                nested_task = payload["result"].get("task_id")
                if nested_task is not None and expected_task_id is not None and nested_task != expected_task_id:
                    return _error("CLIENT_RESULT_TASK_MISMATCH", "Antigravity stream result task_id differs",
                                  requested_model=req_model, event_count=len(events), event_types=event_types)
                if not texts:
                    texts.append(json.dumps(payload["result"], ensure_ascii=False, sort_keys=True))
            elif isinstance(payload.get("result"), str) and not texts:
                texts.append(payload["result"])
            elif isinstance(payload.get("text"), str) and not texts:
                texts.append(payload["text"])

    ok_tools, err_code, err_detail, tool_report = _validate_tool_calls(
        tool_calls,
        allow_file_tools=allow_file_tools,
        allow_mcp_tools=allow_mcp_tools,
        expected_cwd=expected_cwd,
    )
    if not ok_tools:
        return _error(err_code or "UNEXPECTED_TOOL_EVENT", err_detail or "tool error",
                      requested_model=req_model, event_count=len(events), event_types=event_types)

    if len(sessions) > 1:
        return _error("SESSION_MISMATCH", "Antigravity stream emitted multiple session IDs",
                      requested_model=req_model, event_count=len(events), event_types=event_types)
    if not sessions:
        return _error("SESSION_MISSING", "Antigravity stream emitted no conversation/session ID",
                      requested_model=req_model, event_count=len(events), event_types=event_types)
    session_id = next(iter(sessions))
    if expected_session is not None and session_id != str(expected_session):
        return _error("SESSION_MISMATCH", "session ID differs from prepared session",
                      requested_model=req_model, event_count=len(events), event_types=event_types)

    reported = sorted(reported_models)[-1] if reported_models else None
    if expected_model is not None and not allow_tier_fallback:
        if reported is None:
            if require_reported_model:
                return _error("MODEL_MISMATCH", "Antigravity stream emitted no model identifier",
                              requested_model=req_model, reported_model=None,
                              event_count=len(events), event_types=event_types)
        elif reported != str(expected_model):
            return _error("MODEL_MISMATCH", f"model mismatch: expected {expected_model!r}, got {reported!r}",
                          requested_model=req_model, reported_model=reported,
                          event_count=len(events), event_types=event_types)

    if not terminal:
        return _error("NO_TERMINAL_EVENT", "Antigravity stream missing terminal result/done event",
                      requested_model=req_model, reported_model=reported,
                      event_count=len(events), event_types=event_types)

    text = "".join(texts).strip()
    if not text and structured_output is not None:
        text = json.dumps(structured_output, ensure_ascii=False, sort_keys=True)
    # A terminal SUCCESS with no final prose is still acceptable only because
    # the adapter independently verifies the declared artifacts afterwards.
    # A missing artifact can never become RESULT_READY.
    empty_text = not text
    telemetry = build_model_telemetry(req_model, reported)
    return {
        "ok": True,
        "reason_code": "OK_EMPTY_TEXT" if empty_text else "OK",
        "detail": "empty final text; artifact verification is authoritative" if empty_text else None,
        "session_id": session_id,
        "requested_model": telemetry["requested_model"],
        "reported_model": telemetry["reported_model"],
        "model_id": telemetry["reported_model"],
        "model_telemetry": telemetry,
        "text": text,
        "empty_text": empty_text,
        "usage": usage,
        "structured_output": structured_output,
        "num_turns": num_turns,
        "client_report": {
            "protocol": "agy-stream-json",
            "stop_reason": stop_reason,
            "requested_model": telemetry["requested_model"],
            "reported_model": telemetry["reported_model"],
            "usage": usage,
            "num_turns": num_turns,
            "structured_output": structured_output,
            "init": init_meta,
            "text": text,
            "tool_calls": tool_report,
        },
        "event_count": len(events),
        "event_types": event_types,
        "stop_reason": stop_reason,
    }


def parse_agy_json(
    stdout_text: str,
    *,
    expected_session: str | None = None,
    expected_model: str | None = None,
    requested_model: str | None = None,
    expected_task_id: str | None = None,
    allow_file_tools: bool = False,
    allow_mcp_tools: bool = False,
    expected_cwd: str | None = None,
    allow_tier_fallback: bool = False,
    require_reported_model: bool = False,
    stderr_text: str = "",
) -> dict[str, Any]:
    """Parse ``agy.exe --output-format json`` single JSON envelope."""
    req_model = requested_model or expected_model
    objects = list(extract_json_objects(stdout_text or ""))
    if not objects:
        if stderr_text.strip():
            code, detail = classify_cli_error(None, stderr_text)
            return _error(code, detail, requested_model=req_model)
        return _error("INVALID_JSON", "Antigravity stdout contained no JSON object", requested_model=req_model)

    results = [
        obj for obj in objects
        if obj.get("type") in {"result", "response"}
        or obj.get("event") == "result"
        or "result" in obj
        or "response" in obj
        or "status" in obj
        or "conversation_id" in obj
    ]
    if not results:
        return _error("NO_TERMINAL_EVENT", "Antigravity JSON stdout contained no terminal result object", requested_model=req_model)
    if len(results) > 1:
        return _error("INVALID_EVENT", "Antigravity JSON stdout emitted multiple result objects", requested_model=req_model)

    raw_final = results[0]
    final = raw_final.get("result") if raw_final.get("event") == "result" and isinstance(raw_final.get("result"), dict) else raw_final

    reported = final.get("model") or final.get("model_id") or final.get("modelId")
    reported_str = str(reported).strip() if isinstance(reported, str) and reported.strip() else None

    status_upper = str(final.get("status") or "").strip().upper()
    if final.get("is_error") is True or final.get("error") or status_upper in {"ERROR", "FAILED", "CANCELED", "CANCELLED", "INTERRUPTED", "INVALID"}:
        code, detail = classify_cli_error(str(final.get("error") or ""), stderr_text, status=status_upper)
        return _error(code, detail, requested_model=req_model, reported_model=reported_str)

    session = final.get("conversation_id") or final.get("conversationId") or final.get("session_id") or final.get("sessionId")
    if not session:
        return _error("SESSION_MISSING", "Antigravity result has no conversation/session ID", requested_model=req_model, reported_model=reported_str)
    session = str(session)
    if expected_session is not None and session != str(expected_session):
        return _error("SESSION_MISMATCH", "session ID differs from prepared session", requested_model=req_model, reported_model=reported_str)

    if expected_model is not None and not allow_tier_fallback:
        if reported_str is None:
            if require_reported_model:
                return _error("MODEL_MISMATCH", "Antigravity result has no model identifier", requested_model=req_model)
        elif reported_str != str(expected_model):
            return _error("MODEL_MISMATCH", f"model mismatch: expected {expected_model!r}, got {reported_str!r}",
                          requested_model=req_model, reported_model=reported_str)

    ok_tools, err_code, err_detail, tool_report = _validate_tool_calls(
        final.get("tool_calls") or final.get("toolCalls"),
        allow_file_tools=allow_file_tools,
        allow_mcp_tools=allow_mcp_tools,
        expected_cwd=expected_cwd,
    )
    if not ok_tools:
        return _error(err_code or "UNEXPECTED_TOOL_EVENT", err_detail or "tool error", requested_model=req_model, reported_model=reported_str)

    if "response" in final and isinstance(final.get("response"), str):
        payload: Any = final["response"]
    elif "result" in final:
        payload = final["result"]
    else:
        payload = final.get("text")

    nested_task = None
    if isinstance(payload, dict):
        text = payload.get("content") or payload.get("text")
        nested_task = payload.get("task_id")
        if text is None:
            text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    elif isinstance(payload, str):
        text = payload
    else:
        text = None
    if not text and final.get("structured_output") is not None:
        text = json.dumps(final["structured_output"], ensure_ascii=False, sort_keys=True)
    if nested_task is not None and expected_task_id is not None and nested_task != expected_task_id:
        return _error("CLIENT_RESULT_TASK_MISMATCH", "Antigravity result task_id differs", requested_model=req_model, reported_model=reported_str)
    empty_text = not isinstance(text, str) or not text.strip()
    if empty_text:
        text = ""
    usage = final.get("usage")
    telemetry = build_model_telemetry(req_model, reported_str)
    return {
        "ok": True,
        "reason_code": "OK_EMPTY_TEXT" if empty_text else "OK",
        "detail": "empty final text; artifact verification is authoritative" if empty_text else None,
        "session_id": session,
        "requested_model": telemetry["requested_model"],
        "reported_model": telemetry["reported_model"],
        "model_id": telemetry["reported_model"],
        "model_telemetry": telemetry,
        "text": text.strip(),
        "empty_text": empty_text,
        "usage": usage if isinstance(usage, dict) else None,
        "structured_output": final.get("structured_output"),
        "num_turns": final.get("num_turns"),
        "client_report": {
            "protocol": "agy-json",
            "status": status_upper or "SUCCESS",
            "duration_seconds": final.get("duration_seconds"),
            "duration_ms": final.get("duration_ms"),
            "requested_model": telemetry["requested_model"],
            "reported_model": telemetry["reported_model"],
            "num_turns": final.get("num_turns"),
            "structured_output": final.get("structured_output"),
            "usage": usage,
            "text": text.strip(),
            "tool_calls": tool_report,
        },
        "event_count": len(objects),
        "event_types": [str(final.get("type") or status_upper or "result")],
        "stop_reason": str(final.get("stop_reason") or status_upper or "result"),
    }


def parse_agy_stdout(
    stdout_text: str,
    *,
    output_format: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Dispatch between ``stream-json`` NDJSON and single-object ``json``."""
    text = (stdout_text or "").strip()
    if output_format == "stream-json":
        return parse_agy_stream_json(stdout_text, **kwargs)
    if output_format == "json":
        return parse_agy_json(stdout_text, **kwargs)
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) > 1:
        return parse_agy_stream_json(stdout_text, **kwargs)
    if len(lines) == 1:
        try:
            obj = strict_json_loads(lines[0])
        except ValueError:
            return parse_agy_json(stdout_text, **kwargs)
        if isinstance(obj, dict) and (
            obj.get("event") in {"init", "step_update"}
            or obj.get("type") in {"init", "text", "text_delta", "tool_call"}
        ):
            return parse_agy_stream_json(stdout_text, **kwargs)
    return parse_agy_json(stdout_text, **kwargs)


def parse_agentapi_response(stdout_text: str) -> dict[str, Any]:
    """Parse ``language_server.exe agentapi ...`` JSON stdout."""
    text = (stdout_text or "").strip()
    if not text:
        return _error("INVALID_JSON", "agentapi stdout was empty")
    try:
        doc = strict_json_loads(text)
    except ValueError as exc:
        return _error("INVALID_JSON", f"agentapi stdout invalid JSON: {exc}")
    if not isinstance(doc, dict):
        return _error("INVALID_EVENT", "agentapi response is not a JSON object")
    err = doc.get("error")
    if err:
        err_str = str(err)
        if "Unauthenticated" in err_str or "CSRF" in err_str:
            code = "UNAUTHENTICATED"
        elif "ANTIGRAVITY_LS_ADDRESS" in err_str:
            code = "LS_ADDRESS_MISSING"
        else:
            code, _ = classify_cli_error(err_str)
        return _error(code, err_str)
    resp = doc.get("response")
    if not isinstance(resp, dict):
        return _error("INVALID_EVENT", "agentapi response missing response object")
    conv_id = resp.get("conversationId") or resp.get("conversation_id") or resp.get("id")
    meta = resp.get("conversationMetadata")
    return {
        "ok": True,
        "reason_code": "OK",
        "detail": None,
        "session_id": str(conv_id) if conv_id else None,
        "response": resp,
        "metadata": meta,
    }


def parse_conversation_state(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize a ``ConversationService/GetConversation`` or ``CreateConversation`` response."""
    if not isinstance(payload, dict):
        raise ValueError("ConversationService payload must be a JSON object")
    conv = payload.get("conversation") if isinstance(payload.get("conversation"), dict) else payload
    conv_id = conv.get("id")
    if not isinstance(conv_id, str) or not conv_id:
        raise ValueError("Conversation object missing 'id'")
    metadata = conv.get("metadata") or {}
    annotations = conv.get("annotations") or {}
    state = conv.get("state") or {}
    reported_model = metadata.get("model") or state.get("model")
    return {
        "conversation_id": conv_id,
        "run_state": str(state.get("runState") or "RUN_STATE_UNSPECIFIED"),
        "summary": state.get("summary") or "",
        "update_time": state.get("updateTime"),
        "create_time": metadata.get("createTime"),
        "project_id": metadata.get("projectId"),
        "root_conversation_id": metadata.get("rootConversationId"),
        "parent_conversation_id": metadata.get("parentConversationId"),
        "title": annotations.get("title"),
        "archived": bool(annotations.get("archived", False)),
        "tags": list(annotations.get("tags") or metadata.get("tags") or []),
        "reported_model": str(reported_model).strip() if isinstance(reported_model, str) and reported_model.strip() else "unknown",
    }


__all__ = [
    "classify_cli_error",
    "parse_agentapi_response",
    "parse_agy_json",
    "parse_agy_stdout",
    "parse_agy_stream_json",
    "parse_conversation_state",
]
