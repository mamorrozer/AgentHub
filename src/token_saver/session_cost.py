"""Cost-aware choice between resuming a session and starting a compact one.

RC1.2 asks Token-Saver to choose between ``Session Resume`` and a streamlined
new session instead of always resuming.  AgentHub does not expose real token
counts for conversations, so this module uses a **character proxy** only.  It
is explicit in the result: ``basis = CHARS_PROXY_NOT_TOKENS``.  Real token
savings remain ``NOT_MEASURED`` until a client reports usage.

Rules:
* Only sessions whose client is resumable and whose status is COMPLETED/ACTIVE
  are candidates; UNCERTAIN/UNKNOWN/manual-reconcile entries never resume.
* Resume is chosen when the estimated resume context is not materially larger
  than the compact handoff budget (default 1.25x).
* Otherwise start fresh with the compact contract.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

SCHEMA = "agenthub.token-saver.session-strategy/1"
DEFAULT_FRESH_CHARS = 2400
DEFAULT_MAX_RESUME_RATIO = 1.25

_RESUMABLE_CLIENTS = {"antigravity", "agenthub_v14"}
_BAD_STATUSES = {"UNCERTAIN", "UNKNOWN", "FAILED", "BLOCKED", "CANCELLED",
                 "PAUSED_RECONCILE", "MANUAL_RECONCILE"}


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return default


def _session_file_size(project: Path, session_id: str) -> int:
    """Best-effort size of an on-disk session transcript."""
    candidates = [
        project / ".agenthub_personal" / "sessions" / ("%s.json" % session_id),
        project / ".agenthub_personal" / "antigravity" / ("%s.jsonl" % session_id),
        project / ".agenthub_personal" / "antigravity" / ("%s.json" % session_id),
    ]
    for path in candidates:
        try:
            if path.is_file():
                return path.stat().st_size
        except OSError:
            continue
    return 0


def _entries(project: Path) -> list:
    doc = _read_json(project / ".agenthub_personal" / "sessions" / "client_sessions.json", {})
    entries = doc.get("entries") if isinstance(doc, dict) else None
    if isinstance(entries, list):
        return entries
    # Fallback: derive from state when the index has not been synced yet.
    state = _read_json(project / ".agenthub_personal" / "state.json", {})
    steps = state.get("steps") if isinstance(state, dict) else []
    out = []
    for step in steps or []:
        sid = str(step.get("antigravity_session_id") or "").strip()
        if not sid:
            continue
        out.append({
            "client_id": step.get("agent") or "antigravity",
            "session_id": sid,
            "step_id": step.get("step_id"),
            "status": step.get("status"),
            "updated_at": step.get("finished_at") or step.get("started_at") or "",
        })
    return out


def _resume_chars(project: Path, entry: Dict[str, Any]) -> int:
    sid = str(entry.get("session_id") or "").strip()
    size = _session_file_size(project, sid) if sid else 0
    # A session id plus checkpoint index is still context even without a file.
    return max(size, 256) + 128


def choose_session_strategy(
    project: Any,
    *,
    fresh_chars: int = DEFAULT_FRESH_CHARS,
    max_resume_ratio: float = DEFAULT_MAX_RESUME_RATIO,
    agent: Optional[str] = None,
    entries: Optional[Iterable[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return a deterministic resume/fresh decision with a character estimate."""
    root = Path(project)
    candidates = list(entries) if entries is not None else _entries(root)
    scored = []
    for entry in candidates:
        if not isinstance(entry, dict):
            continue
        client = str(entry.get("client_id") or entry.get("agent") or "").strip().lower()
        status = str(entry.get("status") or "").strip().upper()
        sid = str(entry.get("session_id") or "").strip()
        if not sid or client not in _RESUMABLE_CLIENTS:
            continue
        if status in _BAD_STATUSES or status not in {"COMPLETED", "ACTIVE", ""}:
            continue
        if bool(entry.get("requires_manual_reconcile") or entry.get("manual_reconcile")):
            continue
        if agent and client != str(agent).strip().lower():
            continue
        chars = _resume_chars(root, entry)
        scored.append({"entry": entry, "chars": chars, "client_id": client})

    base = {
        "schema": SCHEMA,
        "basis": "CHARS_PROXY_NOT_TOKENS",
        "fresh_chars": int(fresh_chars),
        "max_resume_ratio": float(max_resume_ratio),
        "candidates": len(scored),
    }
    if not scored:
        return {
            **base, "choice": "fresh", "reason_code": "NO_RESUMABLE_SESSION",
            "resume_chars": 0, "session_id": "", "client_id": "",
            "step_id": "", "saved_chars_estimate": int(fresh_chars),
            "note": "no resumable session; start a compact new session",
        }
    best = min(scored, key=lambda item: item["chars"])
    threshold = int(int(fresh_chars) * float(max_resume_ratio))
    if best["chars"] <= threshold:
        entry = best["entry"]
        return {
            **base,
            "choice": "resume",
            "reason_code": "RESUME_WITHIN_CHAR_BUDGET",
            "resume_chars": int(best["chars"]),
            "session_id": str(entry.get("session_id") or ""),
            "client_id": best["client_id"],
            "step_id": str(entry.get("step_id") or ""),
            "saved_chars_estimate": max(0, int(fresh_chars) - int(best["chars"])),
            "note": "resume is cheaper than a fresh compact handoff under the char proxy",
        }
    return {
        **base,
        "choice": "fresh",
        "reason_code": "RESUME_TOO_EXPENSIVE",
        "resume_chars": int(best["chars"]),
        "session_id": str(best["entry"].get("session_id") or ""),
        "client_id": best["client_id"],
        "step_id": str(best["entry"].get("step_id") or ""),
        "saved_chars_estimate": 0,
        "note": "resume context exceeds the compact-handoff budget; start fresh",
    }
