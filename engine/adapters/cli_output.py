"""Strict parsing of Doubao CLI non-interactive output.

The CLI writes run logs and a final JSON object to stdout.  They are NOT the
same thing:

  * run logs may contain an internal ``root_session_id``;
  * the final JSON contains the authoritative ``session_id``;
  * ``result.content`` is model text, not a task verdict;
  * ``tool_calls`` / ``tool_calls_truncated`` describe model tool activity;
  * ``is_error`` and the process exit code are independent signals.

A process exit with HTTP-style success never proves a business task finished.
This module only classifies what the CLI actually emitted; Leader MCP readback
remains mandatory for any business verdict.
"""

from __future__ import annotations

import json
import re

from supervision import tool_call_allowed

_ROOT_SESSION_RE = re.compile(
    r"(?i)\broot_session_id\b\s*[:=]\s*[\"']?([A-Za-z0-9_.:-]{4,})"
)
_RESULT_KEYS = (
    "session_id", "sessionId", "conversationId", "subtype", "is_error",
    "isError", "tool_calls", "toolCalls", "tool_calls_truncated", "result",
)


def _as_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes"):
            return True
        if lowered in ("false", "0", "no", ""):
            return False
    return None


def _iter_json_objects(text):
    """Yield JSON objects embedded anywhere in a mixed log/JSON stdout."""
    decoder = json.JSONDecoder()
    cursor = 0
    while True:
        start = text.find("{", cursor)
        if start < 0:
            return
        try:
            obj, end = decoder.raw_decode(text[start:])
        except ValueError:
            cursor = start + 1
            continue
        if isinstance(obj, dict):
            yield obj
        cursor = start + max(1, end)


def _looks_like_cli_result(obj):
    return any(key in obj for key in _RESULT_KEYS)


def extract_final_json(stdout_text):
    """Return the last CLI-result-shaped JSON object, else the last JSON object.

    ``(None, reason)`` is returned when stdout has no parseable JSON object.
    Log lines are never converted into a session id.
    """
    if not stdout_text or not stdout_text.strip():
        return None, "EMPTY_STDOUT"
    objects = list(_iter_json_objects(stdout_text))
    if not objects:
        return None, "NO_JSON_OBJECT"
    for obj in reversed(objects):
        if _looks_like_cli_result(obj):
            return obj, None
    return objects[-1], None


def _find_key(obj, *names):
    if not isinstance(obj, dict):
        return None
    for name in names:
        if name in obj:
            return obj[name]
    return None


def parse_cli_output(stdout_text, stderr_text=None, exit_code=None,
                     task_id=None, allowed_tools=()):
    """Parse one CLI invocation into explicit, separately named fields.

    ``allowed_tools`` filtering is EVIDENCE CLASSIFICATION ONLY.  This module
    does not proxy the CLI's MCP traffic and therefore cannot enforce scope;
    any accepted/rejected counts are recorded for later Leader reconciliation.
    """
    final, reason = extract_final_json(stdout_text)
    result = {
        "parse_ok": final is not None,
        "parse_error": reason,
        "final_json": final,
        "session_id": None,
        "root_session_id": None,
        "result_content": None,
        "tool_calls": None,
        "tool_call_count": 0,
        "tool_calls_truncated": None,
        "is_error": None,
        "subtype": None,
        "duration_ms": None,
        "provider_usage": None,
        "tool_calls_allowed": 0,
        "tool_calls_rejected": 0,
        "tool_scope_note": "classification only; no MCP proxy enforcement in this process",
        "exit_code": exit_code,
        "stderr_tail": (stderr_text or "")[-2000:] or None,
        "verdict": "PARSE_FAILED",
    }
    text = stdout_text or ""
    root_match = _ROOT_SESSION_RE.search(text)
    if root_match:
        # Recorded for diagnostics ONLY. Never promoted to session_id.
        result["root_session_id"] = root_match.group(1)
    if final is None:
        return result

    session = _find_key(final, "session_id", "sessionId", "conversationId")
    result["session_id"] = str(session) if session else None
    payload = _find_key(final, "result")
    if isinstance(payload, dict):
        result["result_content"] = payload.get("content")
        if result["result_content"] is None and isinstance(payload.get("text"), str):
            result["result_content"] = payload.get("text")
    elif isinstance(payload, str):
        # Some builds return the model text directly as result.
        result["result_content"] = payload
    elif "content" in final:
        result["result_content"] = final.get("content")

    tool_calls = _find_key(final, "tool_calls", "toolCalls")
    if tool_calls is None and isinstance(payload, dict):
        tool_calls = _find_key(payload, "tool_calls", "toolCalls")
    if isinstance(tool_calls, list):
        result["tool_calls"] = tool_calls
        result["tool_call_count"] = len(tool_calls)
    elif isinstance(tool_calls, dict):
        result["tool_calls"] = tool_calls
        result["tool_call_count"] = len(tool_calls)
    elif tool_calls is not None:
        result["tool_calls"] = tool_calls

    usage = _find_key(final, "usage")
    if usage is None and isinstance(payload, dict):
        usage = _find_key(payload, "usage")
    if isinstance(usage, dict):
        result["provider_usage"] = usage

    if isinstance(result["tool_calls"], (list, dict)):
        calls = result["tool_calls"]
        values = calls.values() if isinstance(calls, dict) else calls
        for call in values:
            if task_id is not None and tool_call_allowed(call, task_id, allowed_tools):
                result["tool_calls_allowed"] += 1
            else:
                result["tool_calls_rejected"] += 1

    truncated = _find_key(final, "tool_calls_truncated", "toolCallsTruncated")
    if truncated is None and isinstance(payload, dict):
        truncated = _find_key(payload, "tool_calls_truncated", "toolCallsTruncated")
    result["tool_calls_truncated"] = _as_bool(truncated)

    result["is_error"] = _as_bool(_find_key(final, "is_error", "isError"))
    result["subtype"] = _find_key(final, "subtype")
    result["duration_ms"] = _find_key(final, "duration_ms")

    failed_subtype = isinstance(result["subtype"], str) and result["subtype"].lower() in (
        "error", "failure", "failed",
    )
    if exit_code is not None and exit_code != 0:
        result["verdict"] = "EXIT_NONZERO"
    elif result["is_error"] is True or failed_subtype:
        result["verdict"] = "CLI_REPORTED_ERROR"
    elif result["tool_call_count"] > 0:
        result["verdict"] = "CLI_TOOL_CALLS_OBSERVED"
    else:
        result["verdict"] = "CLI_SUCCESS_NO_TOOL_CALLS"
    return result
