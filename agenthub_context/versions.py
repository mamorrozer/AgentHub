# -*- coding: utf-8 -*-
"""Source versions: labels, sequence numbers, and a deterministic digest.

A conclusion produced against v1.0 must never look current when v2.0 exists.
This module gives every source a comparable (seq, label, digest) triple and
answers "which version is current for this project?".
"""
from __future__ import annotations

import re
from typing import Iterable

from .util import canonical_json, sha256_text

_VERSION_RE = re.compile(r"(\d+)(?:[.\-_](\d+))?(?:[.\-_](\d+))?")


def seq_from_label(label: str) -> int:
    """Turn v1 / v1.2 / 0.3.0-dev into a monotonic sequence.

    Major dominates: v2.0 > v1.9.  Minor and patch are packed into the lower
    digits so ordinary releases compare correctly without a full semver parser.
    """
    text = str(label or "").strip().lower().lstrip("v")
    m = _VERSION_RE.search(text)
    if not m:
        return 0
    major = int(m.group(1))
    minor = int(m.group(2) or 0)
    patch = int(m.group(3) or 0)
    return major * 10000 + minor * 100 + patch


def from_doc(doc: dict) -> dict:
    """Read an explicit version declaration from a structured document."""
    if not isinstance(doc, dict):
        return {"label": "", "seq": 0, "digest": ""}
    for key in ("source_version", "version"):
        value = doc.get(key)
        if isinstance(value, dict):
            label = str(value.get("label") or value.get("version") or "")
            seq = value.get("seq")
            # A parseable label is the canonical ordering; an explicit seq is
            # only used when the label carries no number (otherwise v1.9 with
            # seq=1 would sort below v2.1 with seq=2 but above a VERSION.json
            # of 2.1.0 — two incompatible scales).
            derived = seq_from_label(label) if label else 0
            if derived:
                seq = derived
            elif seq is None:
                seq = 0
            return {"label": label, "seq": int(seq), "digest": str(value.get("digest") or "")}
        if isinstance(value, str) and value:
            return {"label": value, "seq": seq_from_label(value), "digest": ""}
    baseline = doc.get("baseline")
    if isinstance(baseline, dict):
        label = str(baseline.get("label") or "")
        if label:
            return {"label": label, "seq": seq_from_label(label), "digest": ""}
    return {"label": "", "seq": 0, "digest": ""}


def from_filename(name: str) -> dict:
    """RESULT_v2.json -> v2 (seq 2).  Other names yield an empty version."""
    low = (name or "").lower()
    m = re.search(r"(?:result|report|status)[-_]?v?(\d+(?:[.\-_]\d+)?)", low)
    if not m:
        return {"label": "", "seq": 0, "digest": ""}
    label = "v" + m.group(1).replace("_", ".").replace("-", ".")
    return {"label": label, "seq": seq_from_label(label), "digest": ""}


def make(label: str, seq: int, digest: str = "") -> dict:
    return {"label": str(label or ""), "seq": int(seq or 0), "digest": str(digest or "")}


def current_of(sources: Iterable[dict], declared: dict | None = None) -> dict:
    """Pick the newest declared source version; fall back to VERSION.json."""
    best = {"label": "", "seq": 0, "digest": ""}
    for source in sources:
        version = source.get("version") or {}
        if int(version.get("seq", 0) or 0) > int(best.get("seq", 0) or 0):
            best = dict(version)
    if best["seq"] == 0 and declared and declared.get("seq"):
        best = dict(declared)
    if best["seq"] == 0 and declared and declared.get("label"):
        best = dict(declared)
    return best


def tree_digest(sources: Iterable[dict]) -> str:
    """Digest of source identities + hashes, used to bind summaries to inputs."""
    rows = sorted(
        (str(s.get("path")), str(s.get("sha256")), int((s.get("version") or {}).get("seq", 0) or 0))
        for s in sources
    )
    return sha256_text(canonical_json(rows))


def is_stale(version: dict, current_seq: int) -> bool:
    return current_seq > 0 and int((version or {}).get("seq", 0) or 0) < current_seq


def sort_key(version: dict) -> tuple[int, str]:
    return (int((version or {}).get("seq", 0) or 0), str((version or {}).get("label", "")))
