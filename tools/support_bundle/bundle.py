# -*- coding: utf-8 -*-
"""Assemble a previewable, offline-only support bundle zip."""

from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from .collect import collect
from .redact import redact_text

README = """AgentHub support bundle
=========================

This archive is generated locally and is never uploaded by the tool.

Contains:
- system.json   versions / OS / Python only
- tools.json    which clients are installed and their reported version
- config.json   config field names and types only (no values)
- logs.json     explicit log excerpts, last lines only, redacted
- errors.json   error code -> short advice
- repro.json    reproduction commands, paths redacted
- manifest.json file list, sizes and SHA-256

Does NOT contain prompt bodies, credentials, account identifiers, real
session IDs, private paths, or project source.
"""


def _json_bytes(document):
    return (json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n").encode("utf-8")


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def build_documents(**kwargs):
    return collect(**kwargs)


def _entries(documents):
    raw = [("README.txt", README.encode("utf-8"))]
    for name in ("system", "tools", "config", "logs", "errors"):
        raw.append(("%s.json" % name, _json_bytes(documents[name])))
    raw.append(("repro.json", _json_bytes(documents["repro"])))
    entries, redactions = [], {}
    for name, data in raw:
        text = data.decode("utf-8", errors="replace")
        clean, counts = redact_text(text)
        for key, value in counts.items():
            redactions[key] = redactions.get(key, 0) + value
        entries.append((name, clean.encode("utf-8"), counts))
    return entries, redactions


def preview_manifest(documents):
    """Return the exact file list/hashes without writing anything."""
    entries, redactions = _entries(documents)
    rows = []
    for name, data, counts in entries:
        rows.append({"name": name, "bytes": len(data), "sha256": _sha256(data),
                     "already_clean": not counts,
                     "redactions": sum(counts.values())})
    return {
        "schema": "agenthub.support.manifest/1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": rows,
        "total_bytes": sum(row["bytes"] for row in rows),
        "redactions": redactions,
        "upload": False,
        "preview": True,
        "policy": {
            "prompt_bodies": "excluded",
            "credentials": "excluded",
            "accounts": "excluded",
            "session_ids": "redacted",
            "private_paths": "redacted",
            "project_source": "excluded",
        },
    }


def build_bundle(out, documents=None, **kwargs):
    documents = documents or build_documents(**kwargs)
    preview = preview_manifest(documents)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    entries, _ = _entries(documents)
    manifest = dict(preview, preview=False, zip_name=out.name)
    manifest["files"].append({"name": "manifest.json", "bytes": None,
                              "sha256": None, "already_clean": True})
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data, _counts in entries:
            archive.writestr(name, data)
        archive.writestr("manifest.json",
                         json.dumps(manifest, ensure_ascii=False, indent=2,
                                    sort_keys=True) + "\n")
    manifest["written_to"] = str(out)
    manifest["zip_bytes"] = out.stat().st_size
    return manifest

