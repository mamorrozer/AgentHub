"""Canonical event and usage normalization for all five worker clients.

The adapter still owns its client-specific parser.  This module is a second,
read-only projection of the raw stdout/stderr kept by the broker, so the
Controller can audit every client in one vocabulary.

Billing language is deliberately conservative:

* `cached_input_tokens` are reported cache reads;
* `uncached_input_tokens` is `input_tokens - cached_input_tokens`;
* `provider_reported_cost` is a client report, not an invoice;
* `verified_billable_tokens` stays null unless a provider receipt says
  otherwise.  No field named `billable_input_tokens` is emitted.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SCHEMA = "agenthub.l01.worker-event/1"
USAGE_SCHEMA = "agenthub.l01.usage/1"


def _int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def _lines(text: str):
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            yield value


def _event(kind: str, *, client: str, session_id=None, detail=None, **data):
    return {
        "schema": SCHEMA,
        "client_id": client,
        "kind": kind,
        "session_id": session_id,
        "detail": detail,
        "data": data,
    }


def normalize_usage(client: str, raw: dict | None) -> dict:
    raw = dict(raw or {})
    input_tokens = _int(raw.get("input_tokens"))
    cached = _int(raw.get("cached_input_tokens"))
    cache_write = _int(raw.get("cache_write_input_tokens"))
    if cached is None:
        cached = _int(raw.get("cache_read_input_tokens"))
    if cache_write is None:
        cache_write = _int(raw.get("cache_creation_input_tokens"))
    output = _int(raw.get("output_tokens"))
    reasoning = _int(raw.get("reasoning_output_tokens"))
    uncached = None
    inconsistent = False
    if input_tokens is not None and cached is not None:
        if cached > input_tokens:
            inconsistent = True
        else:
            uncached = input_tokens - cached
    total = None
    if input_tokens is not None and output is not None:
        total = input_tokens + output + (cache_write or 0)
    cost = raw.get("total_cost_usd")
    amount = None
    if isinstance(cost, (int, float)) and not isinstance(cost, bool):
        amount = float(cost)
    return {
        "schema": USAGE_SCHEMA,
        "client_id": client,
        "input_tokens": input_tokens,
        "cached_input_tokens": cached,
        "uncached_input_tokens": uncached,
        "cache_write_input_tokens": cache_write,
        "output_tokens": output,
        "reasoning_output_tokens": reasoning,
        "total_tokens": total,
        "provider_reported_cost": ({
            "amount": amount, "currency": "USD",
            "source": "CLIENT_REPORTED", "verified": False,
        } if amount is not None else None),
        # A cache read is not a billable unit and a client report is not an
        # invoice.  Both stay explicit rather than being renamed.
        "verified_billable_tokens": None,
        "billing_basis": ("CLIENT_REPORTED_USAGE_NOT_INVOICE"
                          if amount is not None else "REPORTED_USAGE_ONLY"),
        "inconsistent_cache_report": inconsistent,
    }


def normalize_deepseek(stdout: str, stderr: str = "") -> dict:
    events = []
    usage_raw = {}
    session_id = None
    terminal = None
    for item in _lines(stdout):
        kind = str(item.get("type") or "")
        if kind == "system" and item.get("subtype") == "init":
            session_id = item.get("session_id")
            events.append(_event("session.started", client="deepseek",
                                 session_id=session_id,
                                 model=item.get("model"),
                                 permission_mode=item.get("permissionMode")))
        elif kind == "assistant":
            message = item.get("message") or {}
            session_id = item.get("session_id") or session_id
            for block in (message.get("content") or []):
                if block.get("type") == "tool_use":
                    events.append(_event("tool.call", client="deepseek",
                                         session_id=session_id,
                                         tool=block.get("name"),
                                         tool_id=block.get("id")))
                elif block.get("type") == "text":
                    events.append(_event("message", client="deepseek",
                                         session_id=session_id, text=block.get("text")))
        elif kind == "result":
            session_id = item.get("session_id") or session_id
            usage_raw = dict(item.get("usage") or {})
            if item.get("total_cost_usd") is not None:
                usage_raw["total_cost_usd"] = item.get("total_cost_usd")
            terminal = {
                "is_error": bool(item.get("is_error")),
                "subtype": item.get("subtype"),
                "text": item.get("result"),
            }
            events.append(_event("turn.completed", client="deepseek",
                                 session_id=session_id,
                                 subtype=item.get("subtype"),
                                 is_error=bool(item.get("is_error")),
                                 total_cost_usd=item.get("total_cost_usd")))
    if terminal is None:
        events.append(_event("error", client="deepseek", detail="NO_TERMINAL_RESULT"))
    for line in (stderr or "").splitlines():
        if line.strip():
            events.append(_event("stderr", client="deepseek", text=line[:400]))
    return {"events": events, "usage": normalize_usage("deepseek", usage_raw),
            "session_id": session_id, "reported_model": None, "terminal": terminal}


def normalize_codex(stdout: str, stderr: str = "") -> dict:
    events = []
    usage_raw = {}
    session_id = None
    reported_model = None
    terminal = None
    for item in _lines(stdout):
        kind = str(item.get("type") or "")
        for candidate in (
            item.get("model"),
            (item.get("item") or {}).get("model") if isinstance(item.get("item"), dict) else None,
            (item.get("turn") or {}).get("model") if isinstance(item.get("turn"), dict) else None,
        ):
            if isinstance(candidate, str) and candidate.strip():
                reported_model = candidate.strip()
        if kind == "thread.started":
            session_id = item.get("thread_id")
            events.append(_event("session.started", client="codex", session_id=session_id))
        elif kind == "turn.started":
            events.append(_event("turn.started", client="codex", session_id=session_id))
        elif kind == "item.completed":
            entry = item.get("item") or {}
            if entry.get("type") == "agent_message":
                events.append(_event("message", client="codex", session_id=session_id,
                                     text=entry.get("text")))
            elif entry.get("type") == "file_change":
                events.append(_event("tool.call", client="codex", session_id=session_id,
                                     tool="file_change", path=entry.get("path"),
                                     status=entry.get("status")))
        elif kind == "turn.completed":
            usage_raw = dict(item.get("usage") or {})
            terminal = {"is_error": False, "subtype": "completed"}
            events.append(_event("turn.completed", client="codex", session_id=session_id))
        elif kind == "turn.failed":
            terminal = {"is_error": True, "subtype": "failed",
                        "detail": (item.get("error") or {}).get("message")}
            events.append(_event("error", client="codex", session_id=session_id,
                                 detail=terminal["detail"]))
    if terminal is None:
        events.append(_event("error", client="codex", detail="NO_TERMINAL_TURN"))
    for line in (stderr or "").splitlines():
        if line.strip():
            events.append(_event("stderr", client="codex", text=line[:400]))
    return {"events": events, "usage": normalize_usage("codex", usage_raw),
            "session_id": session_id, "reported_model": reported_model, "terminal": terminal}


def normalize_antigravity(stdout: str, stderr: str = "") -> dict:
    events = []
    usage_raw = {}
    session_id = None
    reported_model = None
    terminal = None
    for item in _lines(stdout):
        etype = str(item.get("event") or item.get("type") or "")
        payload = item.get(etype) if isinstance(item.get(etype), dict) else item
        sid = (
            item.get("conversation_id")
            or item.get("conversationId")
            or payload.get("conversation_id")
            or payload.get("conversationId")
            or item.get("session_id")
            or payload.get("session_id")
        )
        if sid:
            session_id = str(sid)
        mid = (
            item.get("model")
            or item.get("model_id")
            or payload.get("model")
            or payload.get("model_id")
            or payload.get("modelId")
        )
        if isinstance(mid, str) and mid.strip():
            reported_model = mid.strip()
        if isinstance(payload.get("usage"), dict):
            usage_raw = dict(payload["usage"])
        elif isinstance(item.get("usage"), dict):
            usage_raw = dict(item["usage"])
        if etype == "init":
            events.append(_event("session.started", client="antigravity-cli",
                                 session_id=session_id, model=reported_model))
        elif etype == "step_update":
            step_type = str(payload.get("step_type") or "")
            step_state = str(payload.get("state") or "")
            if step_type == "tool" and step_state == "DONE":
                tinfo = payload.get("tool_info") if isinstance(payload.get("tool_info"), dict) else {}
                events.append(_event("tool.call", client="antigravity-cli",
                                     session_id=session_id,
                                     tool=payload.get("tool_name") or tinfo.get("name")))
            delta = payload.get("text_delta")
            if isinstance(delta, str) and delta:
                events.append(_event("message", client="antigravity-cli",
                                     session_id=session_id, text=delta[:2000]))
        elif etype in {"tool_call", "tool_use", "tool"}:
            events.append(_event("tool.call", client="antigravity-cli",
                                 session_id=session_id,
                                 tool=payload.get("name") or payload.get("tool_name") or payload.get("tool")))
        elif etype in {"text", "text_delta", "message"}:
            text = payload.get("text") or payload.get("delta") or payload.get("content")
            if isinstance(text, str) and text:
                events.append(_event("message", client="antigravity-cli",
                                     session_id=session_id, text=text[:2000]))
        elif etype == "error" or item.get("is_error") is True or payload.get("is_error") is True:
            detail = payload.get("message") or payload.get("error") or item.get("message") or item.get("error")
            terminal = {"is_error": True, "subtype": "error", "detail": detail}
            events.append(_event("error", client="antigravity-cli",
                                 session_id=session_id, detail=detail))
        elif etype in {"result", "done", "step_finish", "complete"}:
            status_upper = str(payload.get("status") or item.get("status") or "").strip().upper()
            is_err = status_upper in {"ERROR", "FAILED", "CANCELED", "CANCELLED", "INTERRUPTED", "INVALID"}
            terminal = {
                "is_error": is_err,
                "subtype": status_upper.lower() or "result",
                "text": payload.get("response") or payload.get("result") or payload.get("text"),
                "detail": payload.get("error") or item.get("error"),
            }
            events.append(_event("turn.completed", client="antigravity-cli",
                                 session_id=session_id, is_error=is_err))
    if terminal is None:
        events.append(_event("error", client="antigravity-cli", detail="NO_TERMINAL_RESULT"))
    for line in (stderr or "").splitlines():
        if line.strip():
            events.append(_event("stderr", client="antigravity-cli", text=line[:400]))
    return {"events": events, "usage": normalize_usage("antigravity-cli", usage_raw),
            "session_id": session_id, "reported_model": reported_model, "terminal": terminal}


def normalize_k03(client: str, stdout: str, stderr: str = "") -> dict:
    events = []
    usage_raw = {}
    session_id = None
    terminal = None
    for item in _lines(stdout):
        kind = str(item.get("type") or item.get("event") or "")
        session_id = item.get("session_id") or item.get("sessionId") or session_id
        if kind in {"system", "init", "session.started"}:
            events.append(_event("session.started", client=client, session_id=session_id))
        elif kind in {"assistant", "message", "delta"}:
            text = item.get("text") or item.get("content")
            if text:
                events.append(_event("message", client=client, session_id=session_id,
                                     text=str(text)[:2000]))
        elif kind in {"tool", "tool.call", "tool_use"}:
            events.append(_event("tool.call", client=client, session_id=session_id,
                                 tool=item.get("name") or item.get("tool")))
        elif kind in {"result", "completion", "turn.completed"}:
            usage_raw = dict(item.get("usage") or {})
            terminal = {"is_error": bool(item.get("is_error")),
                        "subtype": item.get("subtype") or "result",
                        "text": item.get("result") or item.get("content")}
            events.append(_event("turn.completed", client=client,
                                 session_id=session_id,
                                 is_error=bool(item.get("is_error"))))
        elif kind in {"error", "turn.failed"}:
            terminal = {"is_error": True, "subtype": "error",
                        "detail": item.get("detail") or item.get("message")}
            events.append(_event("error", client=client, session_id=session_id,
                                 detail=terminal["detail"]))
    if terminal is None:
        events.append(_event("error", client=client, detail="NO_TERMINAL_RESULT"))
    for line in (stderr or "").splitlines():
        if line.strip():
            events.append(_event("stderr", client=client, text=line[:400]))
    return {"events": events, "usage": normalize_usage(client, usage_raw),
            "session_id": session_id, "reported_model": None, "terminal": terminal}


def normalize(client: str, stdout: str, stderr: str = "") -> dict:
    if client.startswith("deepseek"):
        return normalize_deepseek(stdout, stderr)
    if client.startswith("codex"):
        return normalize_codex(stdout, stderr)
    if client.startswith("antigravity") or client.startswith("gemini"):
        return normalize_antigravity(stdout, stderr)
    return normalize_k03(client, stdout, stderr)


def write_events(path: Path, document: dict) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for event in document.get("events") or []:
            stream.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
        stream.write(json.dumps({
            "schema": "agenthub.l01.usage-record/1",
            "client_id": document.get("usage", {}).get("client_id"),
            "usage": document.get("usage"),
        }, ensure_ascii=False, sort_keys=True) + "\n")
    return path
