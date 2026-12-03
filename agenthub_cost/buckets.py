# -*- coding: utf-8 -*-
"""One physical worker must own one quota bucket.

L01's registry uses the key ``codex`` but its native client id is
``codex-deep``.  Policy blocks use the family name while the quota ledger is
keyed by whatever string reached the Gateway, so both ``codex`` and
``codex-deep`` buckets exist in a default install.  Today no single call is
charged twice, but the same physical Codex launch can be *recorded* under two
identities, and a caller that switches the spelling between plan and retry
gets two reservations for one process.

This module makes the alias explicit and gives the Gateway a single
idempotency key, then reports (never silently merges) any historical
duplication that already exists.
"""
from __future__ import annotations

DEFAULT_ALIASES = {"codex-deep": "codex"}

DUAL_SPENT = "DUAL_ALIAS_BUCKETS_SPENT"
DUPLICATE_ALIAS_ROW = "DUPLICATE_ALIAS_BUCKET_ROW"
SHARED_NATIVE_SESSION = "SAME_NATIVE_SESSION_TWO_CLIENTS"
CLEAN = "NO_DUPLICATE_BUCKET"


def aliases(policy: dict | None) -> dict:
    merged = dict(DEFAULT_ALIASES)
    if policy:
        merged.update((policy.get("buckets") or {}).get("aliases") or {})
    return {str(k).lower(): str(v).lower() for k, v in merged.items()}


def bucket_for(client, policy: dict | None = None) -> str:
    """Canonical bucket key for a client spelling."""
    text = str(client or "").strip().lower()
    return aliases(policy).get(text, text)


def is_alias(client, policy: dict | None = None) -> bool:
    return str(client or "").strip().lower() in aliases(policy)


def mapping(policy: dict | None = None) -> dict:
    table = {name: {"alias_of": target, "canonical": target}
             for name, target in aliases(policy).items()}
    for target in set(aliases(policy).values()):
        table.setdefault(target, {"alias_of": None, "canonical": target})
    return {
        "schema": "agenthub.cost_mode.buckets/1",
        "aliases": aliases(policy),
        "table": table,
        "rule": ("policy uses the family name; the quota bucket uses the canonical "
                 "name; one reservation consumes exactly one bucket"),
    }


def guard(client, *, snapshot: dict | None = None, policy: dict | None = None,
          require_single: bool = True) -> dict:
    """Pre-reservation check for a client spelling."""
    canonical = bucket_for(client, policy)
    out = {"schema": "agenthub.cost_mode.bucket-guard/1", "client": str(client or ""),
           "bucket": canonical, "is_alias": is_alias(client, policy),
           "decision": "ALLOW", "code": "SINGLE_BUCKET",
           "checked": []}
    if snapshot:
        buckets = snapshot.get("buckets") or []
        alias_rows = [b for b in buckets
                      if str(b.get("client", "")).lower() in aliases(policy)]
        canonical_rows = [b for b in buckets
                          if str(b.get("client", "")).lower() == canonical]
        out["checked"] = sorted({str(b.get("client")) for b in alias_rows + canonical_rows})
        spent_alias = sum(int(b.get("spent") or 0) for b in alias_rows)
        spent_canonical = sum(int(b.get("spent") or 0) for b in canonical_rows)
        out["spent"] = {"alias": spent_alias, "canonical": spent_canonical}
        if require_single and spent_alias > 0 and spent_canonical > 0:
            out.update(decision="BLOCKED", code=DUAL_SPENT,
                       detail=("both the alias and the canonical bucket have spent "
                               "counts; one physical client would be charged twice"))
        elif require_single and out["is_alias"] and spent_alias > 0:
            out.update(decision="BLOCKED", code=DUPLICATE_ALIAS_ROW,
                       detail=("the alias bucket already carries spend; use the "
                               "canonical bucket %r only" % canonical))
    return out


def inspect(snapshot: dict | None, policy: dict | None = None,
            sessions: dict | None = None) -> dict:
    """Report duplicate bucket rows and duplicated native-session identities."""
    snapshot = snapshot or {}
    buckets = snapshot.get("buckets") or []
    reservations = snapshot.get("reservations") or []
    alias_names = aliases(policy)

    alias_rows = [b for b in buckets if str(b.get("client", "")).lower() in alias_names]
    dual = []
    for name, target in alias_names.items():
        alias_row = next((b for b in buckets
                          if str(b.get("client", "")).lower() == name), None)
        canonical_row = next((b for b in buckets
                              if str(b.get("client", "")).lower() == target), None)
        if alias_row and canonical_row:
            dual.append({
                "alias": name, "canonical": target,
                "alias_limit": alias_row.get("limit"),
                "alias_spent": int(alias_row.get("spent") or 0),
                "canonical_limit": canonical_row.get("limit"),
                "canonical_spent": int(canonical_row.get("spent") or 0),
                "code": (DUAL_SPENT if int(alias_row.get("spent") or 0) > 0
                         and int(canonical_row.get("spent") or 0) > 0
                         else DUPLICATE_ALIAS_ROW),
            })

    by_session = {}
    for row in reservations:
        session = str(row.get("session_id") or "").strip()
        if not session:
            continue
        client = str(row.get("client") or "").lower()
        by_session.setdefault(session, []).append({
            "client": client,
            "bucket": bucket_for(client, policy),
            "state": row.get("state"),
            "reservation_id": row.get("reservation_id"),
            "model": row.get("model"),
        })
    shared = []
    for session, rows in by_session.items():
        spellings = {r["client"] for r in rows}
        families = {r["bucket"] for r in rows}
        if len(spellings) > 1 and len(families) == 1:
            shared.append({"session_id": session, "clients": sorted(spellings),
                           "bucket": sorted(families)[0], "rows": rows,
                           "code": SHARED_NATIVE_SESSION})

    session_duplicates = []
    for entry in (sessions or {}).get("entries") or []:
        sid = str(entry.get("session_id") or "").strip()
        client = str(entry.get("client_id") or "").lower()
        if not sid or not client:
            continue
        if bucket_for(client, policy) == "codex":
            session_duplicates.append({"session_id": sid, "client": client,
                                       "status": entry.get("status")})

    seen = {}
    identity_dupes = []
    for item in session_duplicates:
        seen.setdefault(item["session_id"], set()).add(item["client"])
    for sid, clients in seen.items():
        if len(clients) > 1:
            identity_dupes.append({"session_id": sid, "clients": sorted(clients),
                                   "code": SHARED_NATIVE_SESSION})

    codes = sorted({item["code"] for item in dual}
                   | {item["code"] for item in shared}
                   | {item["code"] for item in identity_dupes}) or [CLEAN]
    return {
        "schema": "agenthub.cost_mode.bucket-audit/1",
        "aliases": alias_names,
        "bucket_rows": len(buckets),
        "reservations": len(reservations),
        "dual_bucket_pairs": dual,
        "shared_native_sessions": shared,
        "session_identity_duplicates": identity_dupes,
        "codes": codes,
        "status": CLEAN if codes == [CLEAN] else "DUPLICATE_FOUND",
        "note": ("duplicates are reported, never auto-merged; merging or zeroing a "
                 "historical bucket needs an owner decision"),
    }
