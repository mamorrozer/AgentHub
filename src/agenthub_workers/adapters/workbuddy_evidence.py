# -*- coding: utf-8 -*-
"""Redacted failure & run evidence snapshot builder for WorkBuddy dual-channel (R17-A10-R5).

Captures bounded, credential-free, path-scrubbed diagnostic evidence *before*
temporary run/broker directories are cleaned up, so a failed or timed-out run
never loses its exit facts, stream metadata, event sequence, broker journal
summary, or HTTP transport observations.

Hard redaction rules:
* Strips all credential-shaped keys recursively via ``agenthub_workers.contract.safe_data``.
* Scrubs Bearer tokens, ``sk-...`` keys, JWTs, AWS keys, cookies, email addresses,
  and user-home absolute filesystem paths.
* Never copies raw prompt text or raw model response body into failure evidence.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from ..contract import REDACTED, redact_text, safe_data
from ..storage import atomic_write_json, sha256_file, utc_now

FAILURE_EVIDENCE_SCHEMA = "agenthub.workbuddy.failure-evidence/1"

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_WIN_USER_PATH_RE = re.compile(r"(?i)[A-Za-z]:[\\/]Users[\\/][^\\/\s\"']+")
_POSIX_USER_PATH_RE = re.compile(r"/(?:Users|home)/[^/\s\"']+")
_COOKIE_HEADER_RE = re.compile(r"(?i)\b(?:cookie|set-cookie|x-api-key|authorization)\s*[:=]\s*[^\r\n;]+")
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:api[_-]?key|token|access_token|secret|key|auth|signature)=)[^&\s\"']+"
)


def sanitize_text_for_evidence(text: str | None, *, max_chars: int = 512) -> str | None:
    """Scrub tokens, cookies, emails, query secrets, and user paths from text."""
    if text is None:
        return None
    cleaned = redact_text(str(text))
    cleaned = _COOKIE_HEADER_RE.sub(REDACTED, cleaned)
    cleaned = _QUERY_SECRET_RE.sub(r"\1" + REDACTED, cleaned)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _WIN_USER_PATH_RE.sub("<USER_HOME>", cleaned)
    cleaned = _POSIX_USER_PATH_RE.sub("<USER_HOME>", cleaned)
    cleaned = cleaned.strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars] + "...[TRUNCATED]"
    return cleaned


def _file_digest_and_size(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {"present": False, "bytes": None, "sha256": None}
    try:
        return {
            "present": True,
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
        }
    except OSError:
        return {"present": False, "bytes": None, "sha256": None}


def _summarize_stream_jsonl(path: Path | None, *, max_events: int = 64) -> dict[str, Any]:
    """Extract only structural event types/subtypes and counts — never raw text."""
    meta = _file_digest_and_size(path)
    summary: dict[str, Any] = {
        **meta,
        "line_count": 0,
        "json_event_count": 0,
        "non_json_lines": 0,
        "event_sequence": [],
        "session_id_present": False,
        "models_observed": [],
    }
    if not meta["present"] or path is None:
        return summary
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return summary
    models: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        summary["line_count"] += 1
        try:
            obj = json.loads(stripped)
        except ValueError:
            summary["non_json_lines"] += 1
            continue
        if not isinstance(obj, dict):
            summary["non_json_lines"] += 1
            continue
        summary["json_event_count"] += 1
        ev_type = str(obj.get("type") or "unknown")
        subtype = obj.get("subtype")
        label = f"{ev_type}:{subtype}" if subtype else ev_type
        if len(summary["event_sequence"]) < max_events:
            summary["event_sequence"].append(label)
        if obj.get("session_id"):
            summary["session_id_present"] = True
        model = obj.get("model") or (obj.get("message") or {}).get("model")
        if isinstance(model, str) and model.strip() and model.strip() not in models:
            models.append(model.strip())
    summary["models_observed"] = models
    return summary


def _summarize_stderr(path: Path | None, *, max_chars: int = 512) -> dict[str, Any]:
    meta = _file_digest_and_size(path)
    summary: dict[str, Any] = {**meta, "redacted_excerpt": None}
    if not meta["present"] or path is None:
        return summary
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return summary
    summary["redacted_excerpt"] = sanitize_text_for_evidence(raw, max_chars=max_chars)
    return summary


def _summarize_host_journal(journal_path: Path | None, *, max_entries: int = 32) -> dict[str, Any]:
    """Extract allowlisted broker journal event types/exit facts without secrets."""
    meta = _file_digest_and_size(journal_path)
    out: dict[str, Any] = {**meta, "entry_count": 0, "entries": []}
    if not meta["present"] or journal_path is None:
        return out
    try:
        lines = journal_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    allow_keys = (
        "event", "type", "kind", "status", "state", "exit_code", "timed_out",
        "launch_id", "at", "timestamp", "reason_code", "reason",
    )
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        out["entry_count"] += 1
        if len(out["entries"]) >= max_entries:
            continue
        try:
            obj = json.loads(stripped)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        picked = {k: obj[k] for k in allow_keys if k in obj}
        out["entries"].append(safe_data(picked))
    return out


def _find_host_journal(search_roots: list[Path]) -> Path | None:
    for root in search_roots:
        if not root or not root.is_dir():
            continue
        direct = root / "host-journal.jsonl"
        if direct.is_file():
            return direct
        for candidate in root.rglob("host-journal.jsonl"):
            if candidate.is_file():
                return candidate
    return None


def capture_redacted_evidence_bundle(
    *,
    route: str,
    client_id: str,
    adapter_id: str,
    execution_form: str,
    requested_model: str | None = None,
    state_document: dict[str, Any] | None = None,
    run_summary: dict[str, Any] | None = None,
    run_root: Path | str | None = None,
    broker_roots: list[Path | str] | None = None,
    evidence_path: Path | str | None = None,
) -> dict[str, Any]:
    """Build (and optionally persist) a redacted evidence snapshot before cleanup.

    Safe to call on both success and failure; guaranteed to never copy raw
    credentials, prompt bodies, response bodies, or user home paths.
    """
    doc = state_document if isinstance(state_document, dict) else {}
    summary = run_summary if isinstance(run_summary, dict) else {}
    resolved_run = Path(run_root) if run_root else None

    if not doc and resolved_run is not None:
        state_file = resolved_run / "state.json"
        if state_file.is_file():
            try:
                loaded = json.loads(state_file.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    doc = loaded
            except (OSError, ValueError):
                doc = {}

    launch = doc.get("launch") if isinstance(doc.get("launch"), dict) else {}
    stdout_path = Path(str(launch["stdout_path"])) if launch.get("stdout_path") else None
    stderr_path = Path(str(launch["stderr_path"])) if launch.get("stderr_path") else None
    if stdout_path is None and resolved_run is not None and (resolved_run / "stdout.log").is_file():
        stdout_path = resolved_run / "stdout.log"
    if stderr_path is None and resolved_run is not None and (resolved_run / "stderr.log").is_file():
        stderr_path = resolved_run / "stderr.log"

    search_roots: list[Path] = []
    if resolved_run is not None:
        search_roots.append(resolved_run)
        if resolved_run.parent.is_dir():
            search_roots.append(resolved_run.parent)
    for item in broker_roots or []:
        if item:
            search_roots.append(Path(item))
    journal_path = _find_host_journal(search_roots)

    client_report = doc.get("client_report") if isinstance(doc.get("client_report"), dict) else {}
    http_obs = doc.get("http_observation") if isinstance(doc.get("http_observation"), dict) else {}
    proc_obs = doc.get("process_observation") if isinstance(doc.get("process_observation"), dict) else {}

    # Strip raw text from client_report copy so response bodies are never persisted here.
    safe_report = {
        k: v for k, v in client_report.items()
        if k not in {"text", "raw_text", "raw_body", "prompt", "messages"}
    }

    polls = summary.get("polls") or []
    last_poll = summary.get("reconcile") or (polls[-1] if polls else {})
    final_status = str(summary.get("final_status") or doc.get("status") or "UNKNOWN")
    reason_code = str(
        doc.get("reason_code")
        or (last_poll.get("reason_code") if isinstance(last_poll, dict) else None)
        or "UNKNOWN"
    )
    reason_detail = sanitize_text_for_evidence(
        doc.get("reason_detail")
        or (last_poll.get("reason_detail") if isinstance(last_poll, dict) else None)
    )

    bundle: dict[str, Any] = {
        "schema": FAILURE_EVIDENCE_SCHEMA,
        "captured_at": utc_now(),
        "captured_before_cleanup": True,
        "route": str(route),
        "client_id": str(client_id),
        "adapter_id": str(adapter_id),
        "execution_form": str(execution_form),
        "requested_model": requested_model,
        "reported_model": (
            http_obs.get("reported_model")
            or safe_report.get("model_id")
            or doc.get("model_id")
        ),
        "identity": safe_data(doc.get("identity") or {}),
        "outcome": {
            "final_status": final_status,
            "reason_code": reason_code,
            "reason_detail": reason_detail,
            "parsed_reason_code": safe_report.get("parsed_reason_code"),
            "external_execution_state": (
                http_obs.get("external_execution_state")
                or doc.get("external_execution_state")
                or "UNKNOWN"
            ),
            "replay_allowed": bool(doc.get("replay_allowed", False)),
            "reconcile_required": bool(doc.get("reconcile_required", final_status == "UNCERTAIN")),
            "next_attempt_required": bool(doc.get("next_attempt_required", final_status != "RESULT_READY")),
            "duration_seconds": summary.get("duration_seconds"),
        },
        "accounting": {
            "local_http_requests": http_obs.get("local_http_requests"),
            "http_request_sent": http_obs.get("http_request_sent"),
            "actual_model_requests": http_obs.get("actual_model_requests"),
            "usage": safe_data(http_obs.get("usage") or safe_report.get("usage")),
            "credits": safe_data(safe_report.get("credits")),
            "cost_status": http_obs.get("cost_status") or "UNKNOWN",
            "zero_cost_assumed": False,
        },
        "process_evidence": {
            "observation": safe_data(proc_obs),
            "stdout_stream": _summarize_stream_jsonl(stdout_path),
            "stderr": _summarize_stderr(stderr_path),
            "host_journal": _summarize_host_journal(journal_path),
        },
        "http_evidence": safe_data({
            k: v for k, v in http_obs.items()
            if k not in {"raw_body", "text", "prompt", "messages"}
        }),
        "client_report_summary": safe_data(safe_report),
        "operations": safe_data(summary.get("operations") or []),
        "redaction": {
            "credentials_stripped": True,
            "raw_body_omitted": True,
            "user_paths_scrubbed": True,
        },
    }

    # Final recursive pass to guarantee zero credential-shaped keys or obvious tokens survive.
    bundle = safe_data(bundle)
    canonical_bytes = json.dumps(bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    bundle["bundle_sha256"] = hashlib.sha256(canonical_bytes).hexdigest()

    if evidence_path is not None:
        target = Path(evidence_path)
        atomic_write_json(target, bundle)
        bundle["persisted_path"] = target.name
        bundle["persisted_sha256"] = sha256_file(target)
    return bundle


__all__ = [
    "FAILURE_EVIDENCE_SCHEMA",
    "capture_redacted_evidence_bundle",
    "sanitize_text_for_evidence",
]
