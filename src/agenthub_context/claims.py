# -*- coding: utf-8 -*-
"""Claim objects: one statement, one class, one provenance, one version.

A *claim* is the smallest unit this service reasons about.  It is deliberately
narrow: subject + predicate + value, plus where it came from (path, line span,
sha) and how it is known (class).  Nothing is merged across classes; a verified
hash and an executor's sentence about that hash remain two rows.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from . import config as C
from .util import canonical_json

_ID_RE = re.compile(r"[^a-z0-9]+")


def normalize_subject(text: str) -> str:
    """Canonical, lower-case subject key.  Stable across re-runs."""
    low = (text or "").strip().lower()
    low = low.replace("\\", "/")
    low = re.sub(r"[\s]+", ".", low)
    low = re.sub(r"[^a-z0-9._:#-]", "", low)
    low = re.sub(r"\.{2,}", ".", low).strip(".")
    return low or "unknown"


def _slug(text: str, maxlen: int = 40) -> str:
    out = _ID_RE.sub("-", (text or "").lower()).strip("-")
    return (out or "x")[:maxlen].strip("-") or "x"


def claim_id(subject: str, predicate: str, value: Any, source_path: str,
             source_sha: str, line: int | None) -> str:
    seed = "|".join([
        normalize_subject(subject), predicate or "", canonical_json(value),
        source_path or "", source_sha or "", str(line or ""),
    ])
    from .util import sha256_text
    return "CLM-" + sha256_text(seed)[:12]


def make_claim(*, subject: str, predicate: str, value: Any, text: str,
               klass: str, path: str, sha256: str, line_start: int | None = None,
               line_end: int | None = None, task_id: str = "", producer: str = "",
               version: dict | None = None, severity: str = "",
               detail: str = "") -> dict:
    if klass not in C.FACT_CLASSES:
        klass = C.PENDING
    subj = normalize_subject(subject)
    cid = claim_id(subj, predicate, value, path, sha256, line_start)
    return {
        "claim_id": cid,
        "subject": subj,
        "predicate": predicate or "value",
        "value": value,
        "text": text or "",
        "detail": detail or "",
        "class": klass,
        "status": C.ACTIVE,
        "task_id": task_id or "",
        "producer": producer or "",
        "severity": severity or "",
        "evidence": [{
            "path": path,
            "sha256": sha256,
            "line_start": line_start,
            "line_end": line_end,
        }],
        "version": version or {"label": "", "seq": 0, "digest": ""},
        "created_at": "",
    }


def subject_family(subject: str, depth: int = 2) -> str:
    parts = subject.split(".")
    return ".".join(parts[:depth])


def dedupe(claims: Iterable[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for row in claims:
        seen.setdefault(row["claim_id"], row)
    return list(seen.values())


def same_topic(left: dict, right: dict) -> bool:
    """Two claims talk about the same measurable thing."""
    return (left.get("subject") == right.get("subject")
            and left.get("predicate") == right.get("predicate"))


def version_seq(row: dict) -> int:
    return int((row.get("version") or {}).get("seq", 0) or 0)


def sort_newest(claims: Iterable[dict]) -> list[dict]:
    return sorted(
        claims,
        key=lambda c: (-version_seq(c), str((c.get("version") or {}).get("label", "")),
                       c.get("created_at", ""), c.get("claim_id", "")),
    )


def annotate_status(claims: list[dict], current_seq: int) -> list[dict]:
    """Compute ACTIVE / SUPERSEDED / STALE without deleting anything.

    Rule: for one (subject, predicate), the newest source version owns the
    status.  Older rows stay as SUPERSEDED (if a newer row exists) or STALE
    (if the source version itself is behind the project's current version and
    nothing re-states the claim).
    """
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in claims:
        groups.setdefault((row["subject"], row["predicate"]), []).append(row)

    for rows in groups.values():
        if rows and rows[0]["subject"].startswith(("artifact.", "path.")):
            # Existence and hashes are recomputed against the disk on every
            # ingest; they are never "old conclusions", whatever version the
            # declaring report carried.
            for row in rows:
                row["status"] = C.ACTIVE
            continue
        versioned = [r for r in rows if version_seq(r) > 0]
        if not versioned:
            # Unversioned sources (memory, session index, task events) describe
            # their own axis and are not "old" just because a RESULT declares a
            # version number.
            for row in rows:
                row["status"] = C.ACTIVE
            continue

        ordered = sort_newest(versioned)
        newest = ordered[0]
        top_seq = version_seq(newest)
        for row in rows:
            if row is newest:
                row["status"] = C.ACTIVE if top_seq >= current_seq else C.STALE
            elif version_seq(row) == 0:
                row["status"] = C.ACTIVE
            elif version_seq(row) < top_seq:
                row["status"] = C.SUPERSEDED
            else:
                # same version, different value -> both stay active so the
                # conflict detector can surface the contradiction.
                row["status"] = C.ACTIVE
    return claims


def active(claims: Iterable[dict]) -> list[dict]:
    return [c for c in claims if c.get("status") == C.ACTIVE]


def by_subject(claims: Iterable[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for row in claims:
        out.setdefault(row["subject"], []).append(row)
    return out


def label_of(row: dict) -> str:
    version = row.get("version") or {}
    if version.get("label"):
        return str(version["label"])
    return "v%d" % version_seq(row) if version_seq(row) else ""


def class_badge(klass: str) -> str:
    return {
        C.VERIFIED: "[V]",
        C.EXECUTOR_REPORT: "[R]",
        C.INFERRED: "[I]",
        C.PENDING: "[P]",
    }.get(klass, "[?]")
