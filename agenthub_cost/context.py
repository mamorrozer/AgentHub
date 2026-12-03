# -*- coding: utf-8 -*-
"""Read only the context this step needs.

Two independent savings live here:

* **project memory** - the memory store is large and mostly irrelevant to the
  current step.  ``memory_slice`` selects the goal, matching constraints and
  decisions, and reports exactly what was left out instead of copying the
  whole history into the prompt.
* **tool results** - a large tool output is not pasted in full.  The prompt
  receives a summary, a line cursor and a handle; ``tool_delta`` reads the next
  chunk, and ``fetch_raw`` retrieves the original only when a step truly needs
  it.

Both are character proxies, never token measurements.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import labels

SCHEMA = "agenthub.cost_mode.context/1"
DEFAULT_SCOPE = ("goal", "constraints", "decisions", "interfaces", "open_questions")


def _memory_path(project) -> Path | None:
    root = Path(project).resolve() / ".agenthub_personal" / "memory_store"
    if not root.is_dir():
        return None
    preferred = root / "projects"
    if preferred.is_dir():
        files = sorted(preferred.glob("*/memory.json"))
        if files:
            return files[0]
    files = sorted(root.rglob("memory.json"))
    return files[0] if files else None


def _json_chars(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True))


def memory_slice(project, *, need=None, max_chars=2400, scope=None) -> dict:
    """Return a bounded, relevance-filtered memory view."""
    path = _memory_path(project)
    scope = list(scope or DEFAULT_SCOPE)
    if path is None:
        return {"schema": SCHEMA + ".memory", "available": False,
                "reason": "NO_MEMORY_STORE", "selected": {}, "chars": 0,
                "basis": labels.UNKNOWN, "query": need,
                "note": "absent memory is not an error; the step proceeds without it"}
    document = json.loads(path.read_text(encoding="utf-8-sig"))
    full_chars = _json_chars(document)
    terms = [t for t in re.split(r"[\s,;、]+", str(need or "").lower()) if t]

    def relevant(text) -> bool:
        if not terms:
            return True
        text = str(text).lower()
        return any(term in text for term in terms)

    selected, omitted = {}, []
    if "goal" in scope:
        goal = document.get("goal") or {}
        selected["goal"] = {"text": goal.get("text") or "",
                            "version": goal.get("version")}
    if "constraints" in scope:
        items = [c for c in document.get("constraints") or []
                 if isinstance(c, dict)]
        keep = [c for c in items if relevant(c.get("text"))] or items[:2]
        selected["constraints"] = [{"id": c.get("id"), "text": c.get("text")}
                                   for c in keep]
        if len(keep) < len(items):
            omitted.append("%d constraints not related to this step"
                           % (len(items) - len(keep)))
    if "decisions" in scope:
        items = [d for d in document.get("decisions") or [] if isinstance(d, dict)]
        keep = [d for d in items if relevant(d.get("text") or d.get("decision"))]
        if not keep:
            keep = items[-2:]
        selected["decisions"] = [{"id": d.get("id"), "text": d.get("text")
                                  or d.get("decision")} for d in keep]
        if len(keep) < len(items):
            omitted.append("%d older decisions not copied" % (len(items) - len(keep)))
    if "open_questions" in scope:
        items = [i for i in document.get("issues_open") or [] if isinstance(i, dict)]
        selected["open_questions"] = [{"id": i.get("id"), "text": i.get("text")}
                                      for i in items[-3:]]
    if "interfaces" in scope:
        changes = [c for c in document.get("requirement_changes") or []
                   if isinstance(c, dict)]
        selected["interfaces"] = [c for c in changes[-2:]]
    selected["progress"] = document.get("progress") or {}

    packed = _json_chars(selected)
    truncated = False
    if packed > int(max_chars):
        text = json.dumps(selected, ensure_ascii=False, sort_keys=True)[:int(max_chars)]
        selected = {"truncated_text": text}
        packed = len(text)
        truncated = True
        omitted.append("memory slice truncated to %d chars" % int(max_chars))

    return {
        "schema": SCHEMA + ".memory",
        "available": True,
        "path": str(path),
        "query": need,
        "selected": selected,
        "chars": packed,
        "full_chars": full_chars,
        "saved_chars_proxy": max(0, full_chars - packed),
        "saved_ratio_proxy": round(max(0, full_chars - packed) / float(full_chars), 4)
        if full_chars else 0.0,
        "omitted": omitted,
        "truncated": truncated,
        "basis": labels.CHARS_PROXY if True else labels.UNKNOWN,
        "token_savings": labels.UNKNOWN,
        "note": ("only fields matched to this step were read; the rest stays on disk "
                 "and can be fetched by path if a later step needs it"),
    }


def _cache_dir(project) -> Path | None:
    if not project:
        return None
    path = Path(project).resolve() / ".agenthub_personal" / "cost_mode" / "tool_cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def tool_result_digest(raw, *, project=None, name="tool", cursor=0,
                       summary_chars=600, inline_raw_chars=1200) -> dict:
    """Summarise a tool result and keep the raw text behind a handle."""
    text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False,
                                                       sort_keys=True, indent=1)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    lines = text.splitlines() or [""]
    total_lines = len(lines)
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", str(name))[:40] or "tool"
    cache = _cache_dir(project)
    handle = None
    if cache is not None:
        target = cache / ("%s-%s.txt" % (digest[:12], safe_name))
        if not target.is_file():
            target.write_text(text, encoding="utf-8")
        handle = str(target)

    if len(text) <= int(inline_raw_chars):
        return {
            "schema": SCHEMA + ".tool-result",
            "name": name, "sha256": digest, "chars": len(text),
            "bytes": len(text.encode("utf-8")), "lines": total_lines,
            "mode": "INLINE_SMALL", "inline_text": text,
            "cursor_in": int(cursor), "cursor_out": total_lines,
            "handle": handle, "basis": labels.ZERO_BY_CONSTRUCTION,
            "token_savings": labels.UNKNOWN,
            "note": "small result; pasting it in full costs less than a handle",
        }

    budget = int(summary_chars)
    head, used = [], 0
    for line in lines:
        if used + len(line) + 1 > budget:
            break
        head.append(line)
        used += len(line) + 1
    tail = lines[-3:]
    summary = "\n".join(head + (["... [%d lines omitted] ..." % max(0, total_lines
                                                                   - len(head) - len(tail))]
                                if total_lines > len(head) + len(tail) else []) + tail)
    return {
        "schema": SCHEMA + ".tool-result",
        "name": name, "sha256": digest, "chars": len(text),
        "bytes": len(text.encode("utf-8")), "lines": total_lines,
        "mode": "SUMMARY_CURSOR_HANDLE",
        "summary": summary,
        "inline_text": summary,
        "cursor_in": int(cursor), "cursor_out": len(head),
        "handle": handle,
        "omitted_chars_proxy": max(0, len(text) - len(summary)),
        "omitted_ratio_proxy": round(max(0, len(text) - len(summary)) / float(len(text)), 4),
        "basis": labels.CHARS_PROXY,
        "token_savings": labels.UNKNOWN,
        "note": ("the prompt receives the summary and a cursor; call tool_delta for "
                 "the next lines or fetch_raw for the original"),
    }


def tool_delta(raw, *, cursor=0, max_chars=1200) -> dict:
    """Next slice of a tool result after ``cursor`` lines."""
    text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
    lines = text.splitlines() or [""]
    start = max(0, int(cursor))
    picked, used = [], 0
    for line in lines[start:]:
        if used + len(line) + 1 > int(max_chars):
            break
        picked.append(line)
        used += len(line) + 1
    out = "\n".join(picked)
    return {
        "schema": SCHEMA + ".tool-delta",
        "cursor_in": start,
        "cursor_out": start + len(picked),
        "lines": len(picked),
        "total_lines": len(lines),
        "text": out,
        "chars": len(out),
        "has_more": start + len(picked) < len(lines),
        "basis": labels.CHARS_PROXY,
        "note": "byte/line slice only; no token claim",
    }


def fetch_raw(handle) -> dict:
    """Explicit on-demand retrieval of the stored original."""
    if not handle:
        return {"ok": False, "code": "NO_HANDLE"}
    path = Path(handle)
    if not path.is_file():
        return {"ok": False, "code": "HANDLE_MISSING", "handle": str(path)}
    text = path.read_text(encoding="utf-8")
    return {"ok": True, "handle": str(path), "text": text, "chars": len(text),
            "basis": labels.MEASURED,
            "note": "raw text was read only because a step asked for it"}
