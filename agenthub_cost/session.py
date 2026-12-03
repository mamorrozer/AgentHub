# -*- coding: utf-8 -*-
"""Reuse a valid session before paying for a fresh handoff.

Token-Saver already owns the resume/fresh arithmetic (character proxy, 1.25x
ratio).  This module applies the same rule to the L01 session index, including
the ``codex``/``codex-deep`` alias, and adds the one N05 requirement Token-Saver
does not cover: a *same-task* session is reused whenever it is still valid,
without rebuilding the whole context.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import buckets, labels

SCHEMA = "agenthub.cost_mode.session/1"
OK_STATUSES = {"ACTIVE", "COMPLETED", "RESULT_READY", "CLEANED"}


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return default


def entries(project) -> list:
    doc = _read_json(Path(project).resolve() / ".agenthub_personal" / "sessions"
                     / "client_sessions.json", {})
    if not isinstance(doc, dict):
        return []
    return [e for e in doc.get("entries") or [] if isinstance(e, dict)]


def _chars(project, entry) -> int:
    """Best-effort transcript size; never pretends to be a token count."""
    name = str(entry.get("session_id") or "")
    candidates = [
        Path(project).resolve() / ".agenthub_personal" / "sessions" / ("%s.json" % name),
        Path(project).resolve() / ".agenthub_personal" / "codex" / ("%s.jsonl" % name),
        Path(project).resolve() / ".agenthub_personal" / "deepseek" / ("%s.jsonl" % name),
    ]
    for path in candidates:
        try:
            if path.is_file():
                return path.stat().st_size + 128
        except OSError:
            continue
    # No transcript file: session id + checkpoint + hint is still context.
    return 256 + len(str(entry.get("resume_hint") or "")) + 128


def _valid(entry, policy) -> tuple:
    status = str(entry.get("status") or "").upper()
    blocked = set((policy.get("session") or {}).get("blocked_statuses") or [])
    if not entry.get("session_id"):
        return False, "NO_SESSION_ID"
    if status in blocked or status not in OK_STATUSES:
        return False, "STATUS_%s" % (status or "UNKNOWN")
    if bool(entry.get("requires_manual_reconcile") or entry.get("manual_reconcile")):
        return False, "MANUAL_RECONCILE"
    if entry.get("resumable") is False:
        return False, "NOT_RESUMABLE"
    return True, "OK"


def choose(project, *, client=None, task_id=None, policy=None) -> dict:
    policy = policy or {}
    cfg = policy.get("session") or {}
    fresh_chars = int(cfg.get("fresh_chars") or 2400)
    ratio = float(cfg.get("max_resume_ratio") or 1.25)
    canonical = buckets.bucket_for(client, policy) if client else None

    usable, rejected, duplicates = [], [], {}
    for entry in entries(project):
        name = str(entry.get("client_id") or "")
        if canonical and buckets.bucket_for(name, policy) != canonical:
            continue
        ok, code = _valid(entry, policy)
        if not ok:
            rejected.append({"session_id": entry.get("session_id"), "client": name,
                             "reason": code})
            continue
        sid = str(entry.get("session_id"))
        duplicates.setdefault(sid, set()).add(name)
        usable.append({"entry": entry, "chars": _chars(project, entry),
                       "client": name, "same_task": bool(
                           task_id and str(entry.get("task_id") or "").endswith(
                               str(task_id))) or bool(
                           task_id and str(entry.get("task_id") or "") == str(task_id))})
    for sid, clients in duplicates.items():
        if len(clients) > 1:
            duplicated_identity = {"session_id": sid, "clients": sorted(clients)}
            break
    else:
        duplicated_identity = None

    base = {"schema": SCHEMA, "client": client, "task_id": task_id,
            "fresh_chars": fresh_chars, "max_resume_ratio": ratio,
            "basis": labels.CHARS_PROXY, "token_savings": labels.UNKNOWN,
            "candidates": len(usable), "rejected": rejected,
            "duplicate_identity": duplicated_identity}

    if not usable:
        return {**base, "choice": "fresh", "reused": False,
                "reason_code": "NO_VALID_SESSION", "session_id": "",
                "resume_chars": 0, "saved_chars_proxy": fresh_chars,
                "note": "no valid resumable session; a compact fresh handoff is used"}

    same = [c for c in usable if c["same_task"]]
    if cfg.get("prefer_same_task", True) and same:
        best = min(same, key=lambda item: item["chars"])
        return {**base, "choice": "resume", "reused": True,
                "reason_code": "SAME_TASK_REUSE",
                "session_id": str(best["entry"].get("session_id")),
                "resume_chars": int(best["chars"]),
                "saved_chars_proxy": max(0, fresh_chars - int(best["chars"])),
                "note": ("this task already has a valid session; its context is reused "
                         "instead of rebuilding the full history")}

    best = min(usable, key=lambda item: item["chars"])
    threshold = int(fresh_chars * ratio)
    if best["chars"] <= threshold:
        return {**base, "choice": "resume", "reused": True,
                "reason_code": "RESUME_WITHIN_CHAR_BUDGET",
                "session_id": str(best["entry"].get("session_id")),
                "resume_chars": int(best["chars"]),
                "saved_chars_proxy": max(0, fresh_chars - int(best["chars"])),
                "note": "resume context is not materially larger than a fresh handoff"}
    return {**base, "choice": "fresh", "reused": False,
            "reason_code": "RESUME_TOO_EXPENSIVE",
            "session_id": str(best["entry"].get("session_id")),
            "resume_chars": int(best["chars"]), "saved_chars_proxy": 0,
            "note": "resume context exceeds the compact-handoff budget"}


def token_saver_view(project, *, client=None, task_id=None, policy=None) -> dict:
    """Delegate the arithmetic to Token-Saver when its client set matches."""
    decision = choose(project, client=client, task_id=task_id, policy=policy)
    return {"schema": SCHEMA + ".token-saver-view", "decision": decision,
            "reuses": ["token_saver.session_cost.choose_session_strategy thresholds",
                       "token_saver/config.json limits.default_max_context_chars"],
            "note": ("Token-Saver's own resumable-client whitelist does not include the "
                     "L01 CLIs; the same 1.25x rule is applied to the L01 index here")}
