# -*- coding: utf-8 -*-
"""On-demand raw retrieval: a query in, line ranges out.

This is the escape hatch from a summary: when a claim needs checking, the reader
asks for the exact lines instead of re-reading a 200 KB log or a whole report.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import config as C
from . import redact
from .util import is_within, norm_rel, truncate


class RetrievalRefused(Exception):
    pass


def _secret(path: Path) -> bool:
    name = path.name.lower()
    return (name in C.SECRET_NAME_PATTERNS or name.startswith(".env")
            or path.suffix.lower() in C.SECRET_SUFFIXES
            or "credential" in name or "secret" in name)


def search(root: str | Path, query: str, *, paths: list[str] | None = None,
           max_hits: int = 12, context_lines: int = 1, max_line_chars: int = 300) -> dict:
    root = Path(root).resolve()
    query = (query or "").strip()
    if not query:
        raise RetrievalRefused("query is required")
    if not paths:
        raise RetrievalRefused("paths are required: retrieval never scans the whole tree")

    hits: list[dict] = []
    scanned: list[dict] = []
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    for rel in paths[:20]:
        path = (root / rel).resolve()
        if not is_within(root, path):
            raise RetrievalRefused(f"path outside project: {rel}")
        if not path.is_file():
            scanned.append({"path": rel, "exists": False, "hits": 0})
            continue
        if _secret(path):
            scanned.append({"path": rel, "exists": True, "secret": True, "hits": 0})
            continue
        if path.stat().st_size > C.MAX_LOG_PARSE_BYTES:
            scanned.append({"path": rel, "exists": True, "too_large": True, "hits": 0})
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        found = 0
        for idx, line in enumerate(lines):
            if not pattern.search(line):
                continue
            start = max(0, idx - context_lines)
            end = min(len(lines), idx + context_lines + 1)
            body = "\n".join(lines[start:end])
            body, _counts = redact.scan(body)
            hits.append({
                "path": norm_rel(rel),
                "line_start": start + 1,
                "line_end": end,
                "text": truncate(body, max_line_chars * (2 * context_lines + 1)),
            })
            found += 1
            if len(hits) >= max_hits:
                break
        scanned.append({"path": rel, "exists": True, "lines": len(lines), "hits": found})
        if len(hits) >= max_hits:
            break
    return {
        "query": query,
        "hits": hits,
        "scanned": scanned,
        "note": "只返回命中行附近；不返回文件全文",
    }


def read_lines(root: str | Path, rel: str, start: int, end: int | None = None,
               max_chars: int = 4000) -> dict:
    root = Path(root).resolve()
    path = (root / rel).resolve()
    if not is_within(root, path):
        raise RetrievalRefused(f"path outside project: {rel}")
    if not path.is_file():
        raise RetrievalRefused(f"file not found: {rel}")
    if _secret(path):
        raise RetrievalRefused(f"refused: credential-looking file {rel}")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(1, int(start))
    end = min(len(lines), int(end or start))
    body = "\n".join(lines[start - 1:end])
    body, counts = redact.scan(body)
    return {
        "path": norm_rel(rel),
        "line_start": start,
        "line_end": end,
        "total_lines": len(lines),
        "text": truncate(body, max_chars),
        "redaction": redact.summary(counts),
    }
