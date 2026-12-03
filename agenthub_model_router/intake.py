# -*- coding: utf-8 -*-
"""Manual, owner-verified quota and auth facts.

There is no vendor balance API here.  An owner may record what they actually
verified (pricing page, client banner, invoice, a signed-in CLI probe) and that
entry is used by the router with ``MANUAL_OWNER_ENTRY`` provenance.

Guarantees:
* append-only JSON files under ``.agenthub_personal/model_router/``;
* no credential-shaped field is accepted or stored;
* every entry names who verified it, when, and what evidence was seen;
* an expired entry stops counting (the gate reads ``expires_at``/``promo_end``);
* recording a fact never launches a model request and never edits a vendor
  account.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import resources

QUOTA_SCHEMA = "agenthub.model_router.manual_quota/1"
AUTH_SCHEMA = "agenthub.model_router.manual_auth/1"
SECRET_KEYS = ("api_key", "apikey", "secret", "password", "cookie",
               "authorization", "bearer", "private_key", "access_token",
               "refresh_token", "session_token")
UNITS = ("credit", "token", "launch", "request", "CNY")
SOURCES = ("FREE_TIER", "SUBSCRIPTION", "PAYG")


class IntakeError(ValueError):
    pass


def root(project) -> Path:
    return Path(project).resolve() / ".agenthub_personal" / "model_router"


def quota_path(project) -> Path:
    return root(project) / "quota_manual.json"


def auth_path(project) -> Path:
    return root(project) / "auth_manual.json"


def _read(path: Path, schema) -> dict:
    if not path.is_file():
        return {"schema": schema, "entries": []}
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise IntakeError("cannot read %s: %s" % (path, type(exc).__name__))
    if not isinstance(doc, dict) or not isinstance(doc.get("entries"), list):
        raise IntakeError("%s is not a manual-fact document" % path)
    doc.setdefault("schema", schema)
    return doc


def _write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    handle, temp = tempfile.mkstemp(prefix=".manual-", suffix=".json",
                                    dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass


def _secrets(value, path="") -> list:
    hits = []
    if isinstance(value, dict):
        for key, item in value.items():
            lowered = str(key).lower()
            if any(token in lowered for token in SECRET_KEYS):
                hits.append("%s.%s" % (path, key) if path else str(key))
            hits.extend(_secrets(item, "%s.%s" % (path, key) if path else str(key)))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            hits.extend(_secrets(item, "%s[%d]" % (path, index)))
    return hits


def _stamp(value=None) -> str:
    if value:
        parsed = resources.parse_dt(value)
        if parsed is None:
            raise IntakeError("unparseable timestamp %r" % value)
        return parsed.astimezone(timezone.utc).isoformat()
    return datetime.now(timezone.utc).isoformat()


def _entry_id(prefix, service_id, verified_at, salt="") -> str:
    digest = hashlib.sha256(("%s|%s|%s|%s" % (prefix, service_id, verified_at, salt))
                            .encode("utf-8")).hexdigest()
    return "%s-%s" % (prefix, digest[:12])


def record_quota(project, *, service_id, source, unit, amount=None, remaining,
                 expires_at=None, promo_end=None, verified_by, evidence,
                 note=None, resource_class=None, verified_at=None) -> dict:
    service_id = str(service_id or "").strip()
    if not service_id:
        raise IntakeError("service_id is required")
    source = str(source or "").upper()
    if source not in SOURCES:
        raise IntakeError("source must be one of %s" % ", ".join(SOURCES))
    unit = str(unit or "").lower()
    if unit not in UNITS:
        raise IntakeError("unit must be one of %s" % ", ".join(UNITS))
    for label, value in (("amount", amount), ("remaining", remaining)):
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise IntakeError("%s must be a number" % label)
        if float(value) < 0:
            raise IntakeError("%s must not be negative" % label)
    if amount is not None and remaining is not None and float(remaining) > float(amount):
        raise IntakeError("remaining cannot exceed amount")
    verified_by = str(verified_by or "").strip()
    if not verified_by:
        raise IntakeError("verified_by is required: a manual fact needs an owner")
    evidence = str(evidence or "").strip()
    if not evidence:
        raise IntakeError("evidence is required: state what was actually seen")
    for label, value in (("expires_at", expires_at), ("promo_end", promo_end)):
        if value not in (None, "", "UNKNOWN") and resources.parse_dt(value) is None:
            raise IntakeError("%s is not an ISO timestamp" % label)
    payload = {"service_id": service_id, "source": source, "unit": unit,
               "amount": amount, "remaining": remaining,
               "expires_at": expires_at, "promo_end": promo_end,
               "resource_class": resource_class, "note": note}
    hits = _secrets(payload)
    if hits:
        raise IntakeError("credential-shaped fields are refused: %s"
                          % ", ".join(hits))
    path = quota_path(project)
    doc = _read(path, QUOTA_SCHEMA)
    verified_at = _stamp(verified_at)
    entry_id = _entry_id("mq", service_id, verified_at,
                         str(len(doc["entries"])))
    existing = {entry.get("entry_id") for entry in doc["entries"]}
    if entry_id in existing:
        raise IntakeError("duplicate manual entry %r" % entry_id)
    entry = {"entry_id": entry_id, "kind": "quota", "service_id": service_id,
             "quota": {key: payload[key] for key in
                       ("source", "unit", "amount", "remaining",
                        "expires_at", "promo_end")},
             "resource_class": resource_class,
             "verified_by": verified_by, "verified_at": verified_at,
             "evidence": evidence, "note": note,
             "method": "MANUAL_OWNER_ENTRY"}
    doc["entries"].append(entry)
    doc["updated_at"] = verified_at
    _write(path, doc)
    return {"entry": entry, "path": str(path), "schema": QUOTA_SCHEMA}


def record_auth(project, *, service_id, state, verified_by, evidence,
                note=None, checked_at=None) -> dict:
    service_id = str(service_id or "").strip()
    if not service_id:
        raise IntakeError("service_id is required")
    state = str(state or "").upper()
    if state not in (resources.AUTH_VERIFIED, resources.AUTH_FAILED):
        raise IntakeError("manual auth state must be VERIFIED or FAILED")
    verified_by = str(verified_by or "").strip()
    evidence = str(evidence or "").strip()
    if not verified_by or not evidence:
        raise IntakeError("verified_by and evidence are required")
    checked_at = _stamp(checked_at)
    path = auth_path(project)
    doc = _read(path, AUTH_SCHEMA)
    entry_id = _entry_id("ma", service_id, checked_at, str(len(doc["entries"])))
    entry = {"entry_id": entry_id, "kind": "auth", "service_id": service_id,
             "auth": {"state": state}, "verified_by": verified_by,
             "verified_at": checked_at, "evidence": evidence, "note": note,
             "method": "MANUAL_OWNER_ENTRY"}
    hits = _secrets(entry)
    if hits:
        raise IntakeError("credential-shaped fields are refused: %s"
                          % ", ".join(hits))
    doc["entries"].append(entry)
    doc["updated_at"] = checked_at
    _write(path, doc)
    return {"entry": entry, "path": str(path), "schema": AUTH_SCHEMA}


def load(project) -> dict:
    quota_doc = _read(quota_path(project), QUOTA_SCHEMA)
    auth_doc = _read(auth_path(project), AUTH_SCHEMA)
    entries = []
    for entry in quota_doc.get("entries") or []:
        if isinstance(entry, dict):
            entries.append(entry)
    for entry in auth_doc.get("entries") or []:
        if isinstance(entry, dict):
            entries.append(entry)
    return {"schema": "agenthub.model_router.manual_facts/1",
            "quota_path": str(quota_path(project)),
            "auth_path": str(auth_path(project)),
            "entries": entries,
            "path": "%s;%s" % (quota_path(project), auth_path(project))}


def _latest(entries, service_id, kind) -> dict | None:
    candidates = [entry for entry in entries
                  if entry.get("service_id") == service_id
                  and entry.get("kind") == kind]
    if not candidates:
        return None
    return sorted(candidates, key=lambda entry: str(entry.get("verified_at") or ""))[-1]


def apply(services, manual: dict) -> list:
    """Apply the latest manually verified fact per service, preserving evidence."""
    out = [dict(item) for item in services or []]
    entries = (manual or {}).get("entries") or []
    by_service = {}
    for entry in entries:
        by_service.setdefault(entry.get("service_id"), []).append(entry)
    for index, item in enumerate(out):
        sid = item.get("service_id")
        if sid not in by_service:
            continue
        merged = dict(item)
        merged["quota"] = dict(item.get("quota") or {})
        merged["auth"] = dict(item.get("auth") or {})
        applied = []
        quota_entry = _latest(by_service[sid], sid, "quota")
        if quota_entry:
            for key in ("source", "unit", "amount", "remaining",
                        "expires_at", "promo_end"):
                value = (quota_entry.get("quota") or {}).get(key)
                if value is not None:
                    merged["quota"][key] = value
            merged["quota"]["basis"] = "MANUAL_OWNER_ENTRY"
            applied.append(quota_entry["entry_id"])
        auth_entry = _latest(by_service[sid], sid, "auth")
        if auth_entry:
            merged["auth"]["state"] = (auth_entry.get("auth") or {}).get("state")
            merged["auth"]["basis"] = "MANUAL_OWNER_ENTRY"
            merged["auth"]["evidence"] = auth_entry.get("evidence")
            applied.append(auth_entry["entry_id"])
        if applied:
            provenance = dict(item.get("provenance") or {})
            provenance["manual_entries"] = applied
            provenance["manual_verified_by"] = (
                (quota_entry or auth_entry or {}).get("verified_by"))
            provenance["manual_verified_at"] = (
                (quota_entry or auth_entry or {}).get("verified_at"))
            merged["provenance"] = provenance
        out[index] = merged
    return out
