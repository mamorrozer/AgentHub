# -*- coding: utf-8 -*-
"""Strict parser for WorkBuddy / CodeBuddy ``--output-format stream-json``.

Adapted from the TASK46 adapter that produced the recorded evidence
(``evidence/workbuddy/run1/stdout.jsonl``).  Kept as an independent copy so a
review can run on a machine that does not have the TASK46 lab tree, and so a
parser regression cannot be hidden behind an adapter change.

Nothing here claims a client ran.  The parser only classifies bytes; the
caller decides whether the bytes came from a real execution or a fixture.
"""

from __future__ import annotations

import json

AUTH_PATTERNS = (
    "authentication required",
    "please use /login",
    "not logged in",
    "login required",
    "unauthorized",
    "401",
)
QUOTA_PATTERNS = (
    "quota",
    "usage limit",
    "rate limit",
    "429",
    "resource_exhausted",
    "no available credits",
    "余额不足",
    "额度",
)
PERMISSION_PATTERNS = (
    "permission denied",
    "permission_denials",
    "not permitted",
    "tool permission",
    "askuserquestion",
)


def _blank(**extra):
    result = {
        "ok": False,
        "reason_code": "UNKNOWN",
        "detail": None,
        "session_id": None,
        "model_id": None,
        "text": None,
        "usage": None,
        "event_count": 0,
        "event_types": [],
        "stop_reason": None,
        "client_report": None,
        "schema_variant": "STREAM_JSON",
    }
    result.update(extra)
    return result


def decode_jsonl(text):
    """Return (events, error).  A torn line is an explicit protocol error."""
    events = []
    for number, line in enumerate((text or "").splitlines(), 1):
        line = line.strip().lstrip("\ufeff")
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError as exc:
            return events, {"code": "INVALID_JSON_LINE",
                            "detail": "line %d is not JSON: %s" % (number, exc)}
        if not isinstance(value, dict):
            return events, {"code": "INVALID_EVENT",
                            "detail": "line %d is not a JSON object" % number}
        events.append(value)
    return events, None


def _text_blocks(event):
    message = event.get("message") or {}
    for block in message.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            yield str(block.get("text") or "")


def _tool_names(event):
    message = event.get("message") or {}
    for block in message.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "tool_use":
            yield str(block.get("name") or "")


def _matches(text, patterns):
    haystack = (text or "").lower()
    return any(pattern in haystack for pattern in patterns)


def parse_stream(text, *, expected_model=None):
    """Classify a stream-json transcript.

    Returns a dict with ``ok`` plus a stable ``reason_code``.  It never
    converts a client-reported success into an accepted result: artifact
    verification is a separate step in the caller.
    """
    events, error = decode_jsonl(text)
    if error:
        return _blank(reason_code=error["code"], detail=error["detail"],
                      event_count=len(events))
    if not events:
        return _blank(reason_code="NO_TERMINAL_EVENT",
                      detail="stdout contained no stream-json events")

    event_types = []
    session_id = None
    model = None
    tools = []
    texts = []
    tool_calls = []
    result = None
    auth_seen = False
    quota_seen = False

    for event in events:
        event_type = event.get("type")
        event_types.append(event_type)
        if event_type == "system" and event.get("subtype") == "init":
            session_id = event.get("session_id") or session_id
            model = event.get("model") or model
            tools = list(event.get("tools") or [])
        elif event_type == "assistant":
            message = event.get("message") or {}
            model = message.get("model") or model
            tool_calls.extend(_tool_names(event))
            for piece in _text_blocks(event):
                texts.append(piece)
                if _matches(piece, AUTH_PATTERNS):
                    auth_seen = True
                if _matches(piece, QUOTA_PATTERNS):
                    quota_seen = True
        elif event_type == "result":
            result = event

    if result is None:
        return _blank(reason_code="NO_TERMINAL_EVENT",
                      detail="stream ended without a result event",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id)

    errors = " ".join(str(item) for item in (result.get("errors") or []))
    joined = " ".join([errors, " ".join(texts)])
    if auth_seen or _matches(errors, AUTH_PATTERNS):
        return _blank(reason_code="CLIENT_AUTH_REQUIRED",
                      detail="WorkBuddy CLI is not logged in; a human login is required",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id,
                      client_report={"protocol": "workbuddy-stream-json",
                                     "subtype": result.get("subtype"),
                                     "errors": list(result.get("errors") or [])})
    if quota_seen or _matches(joined, QUOTA_PATTERNS):
        return _blank(reason_code="QUOTA_BLOCKED",
                      detail="WorkBuddy reported an exhausted quota or rate limit",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id,
                      client_report={"errors": list(result.get("errors") or [])})
    if result.get("permission_denials"):
        return _blank(reason_code="CLIENT_PERMISSION_REQUIRED",
                      detail="WorkBuddy denied a tool without an interactive prompt",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id,
                      client_report={"permission_denials": result.get("permission_denials")})

    subtype = result.get("subtype")
    is_error = result.get("is_error")
    legacy = subtype is None and is_error is False
    if is_error is not False or (subtype not in {"success", None}) or (
            subtype is None and is_error is None):
        return _blank(reason_code="CLIENT_ERROR_EVENT",
                      detail="result is not a success: subtype=%r is_error=%r" %
                             (subtype, is_error),
                      event_count=len(events), event_types=event_types,
                      session_id=session_id,
                      client_report={"errors": list(result.get("errors") or [])})
    if not session_id:
        return _blank(reason_code="SESSION_MISSING",
                      detail="stream has no session_id", event_count=len(events),
                      event_types=event_types)

    text = "".join(texts).strip()
    if not text:
        return _blank(reason_code="INVALID_EVENT",
                      detail="stream has no assistant text",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id)
    if expected_model and expected_model not in {"auto", ""} and model and model != expected_model:
        return _blank(reason_code="MODEL_MISMATCH",
                      detail="model %r differs from configured %r" % (model, expected_model),
                      event_count=len(events), event_types=event_types,
                      session_id=session_id)

    return {
        "ok": True,
        "reason_code": "OK",
        "detail": None,
        "session_id": str(session_id),
        "model_id": str(model or "auto"),
        "text": text,
        "usage": result.get("usage") if isinstance(result.get("usage"), dict) else None,
        "event_count": len(events),
        "event_types": event_types,
        "stop_reason": subtype or "legacy-success",
        "schema_variant": "LEGACY_RESULT" if legacy else "STREAM_JSON",
        "client_report": {
            "protocol": "workbuddy-stream-json",
            "subtype": subtype,
            "num_turns": result.get("num_turns"),
            "duration_ms": result.get("duration_ms"),
            "usage": result.get("usage"),
            "tools_advertised": tools,
            "tool_calls": tool_calls,
            "legacy_result": legacy,
        },
    }
