# -*- coding: utf-8 -*-
"""Deterministic primitives: hashing, atomic IO, JSON/JSONL, paths, text.

No third-party dependency, no network, no model call.  Same input bytes always
produce the same digests and the same rendered summaries.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

CHUNK = 65536


# --------------------------------------------------------------------------- time
def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def iso_from_ns(ns: int | None) -> str:
    """Deterministic ISO timestamp from a file mtime (0 -> epoch)."""
    value = int(ns or 0) / 1_000_000_000
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


# --------------------------------------------------------------------------- json
def canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def pretty_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=False, ensure_ascii=False, indent=2)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: str | Path, limit: int = 0) -> str:
    """Full-file SHA-256, or a digest over the first ``limit`` bytes."""
    h = hashlib.sha256()
    remaining = limit
    with Path(path).open("rb") as fh:
        while True:
            if limit:
                if remaining <= 0:
                    break
                block = fh.read(min(CHUNK, remaining))
                remaining -= len(block)
            else:
                block = fh.read(CHUNK)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def short_sha(digest: str, n: int = 12) -> str:
    return (digest or "")[:n]


# --------------------------------------------------------------------------- paths
def norm_rel(path: str | Path) -> str:
    text = str(path).replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def path_key(path: str | Path) -> str:
    return norm_rel(path).lower()


def real(path: str | Path) -> Path:
    return Path(os.path.realpath(str(path)))


def is_within(root: str | Path, candidate: str | Path) -> bool:
    root_real = real(root)
    try:
        cand_real = real(candidate)
    except OSError:
        return False
    root_s = os.path.normcase(str(root_real))
    cand_s = os.path.normcase(str(cand_real))
    return cand_s == root_s or cand_s.startswith(root_s + os.sep)


def rel_to(root: str | Path, candidate: str | Path) -> str:
    return norm_rel(os.path.relpath(str(real(candidate)), str(real(root))))


def slug(text: str, maxlen: int = 28) -> str:
    out = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "").strip().lower()).strip("-")
    out = re.sub(r"-{2,}", "-", out)
    out = (out or "")[:maxlen].strip("-")
    if len(out) < 3:
        # Chinese or symbol-only titles would otherwise collapse to one id and
        # silently merge unrelated decisions/issues.  A content hash keeps them
        # distinct and deterministic.
        out = "h" + sha256_text(text or "")[:10]
    return out or "item"


def safe_component(text: str) -> str:
    out = re.sub(r"[^a-zA-Z0-9._-]+", "_", (text or "").strip())
    return out.strip("._") or "item"


def project_key(root: str | Path, name: str = "") -> str:
    root_real = real(root)
    digest = sha256_text(os.path.normcase(str(root_real)))[:10]
    return f"{slug(name or root_real.name)}-{digest}"


# --------------------------------------------------------------------------- io
def atomic_write_text(path: str | Path, text: str) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{time.time_ns()}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(str(tmp), str(target))
    return target


def atomic_write_json(path: str | Path, payload: Any) -> Path:
    return atomic_write_text(path, pretty_json(payload) + "\n")


def read_json(path: str | Path, default: Any = None) -> Any:
    p = Path(path)
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return default


def read_text(path: str | Path, default: str = "") -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return default


def append_jsonl(path: str | Path, payload: Any) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    line = canonical_json(payload) + "\n"
    with target.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(line)
    return target


def read_jsonl(path: str | Path) -> list[dict]:
    p = Path(path)
    if not p.exists():
        return []
    rows: list[dict] = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def write_jsonl(path: str | Path, rows: Iterable[dict]) -> Path:
    text = "".join(canonical_json(row) + "\n" for row in rows)
    return atomic_write_text(path, text)


# --------------------------------------------------------------------------- text
def truncate(text: str, max_chars: int, marker: str = " …[省略 {n} 字符]") -> str:
    text = text or ""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    marker_text = marker.format(n=len(text) - max_chars) if "{n}" in marker else marker
    keep = max(1, max_chars - len(marker_text))
    return text[:keep].rstrip() + marker_text


def one_line(text: str, max_chars: int = 240) -> str:
    text = " ".join((text or "").split())
    return truncate(text, max_chars)


def human_bytes(n: int) -> str:
    n = int(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


WORD_RE = re.compile(r"[A-Za-z0-9_.\-#]+|[\u4e00-\u9fff]{2,}")


def terms(text: str) -> set[str]:
    return {t.lower() for t in WORD_RE.findall(text or "") if len(t) > 1}


def contains_ci(haystack: str, needle: str) -> bool:
    return bool(needle) and needle.lower() in (haystack or "").lower()


def line_of_offset(text: str, offset: int) -> int:
    """1-based line number for a character offset."""
    return text.count("\n", 0, max(0, offset)) + 1


def locate_key_span(text: str, key: str) -> tuple[int, int] | None:
    """Best-effort deterministic line span for a JSON key occurrence."""
    needle = f'"{key}"'
    idx = text.find(needle)
    if idx < 0:
        return None
    start = line_of_offset(text, idx)
    # span until the matching comma/brace at depth 0, at most 40 lines
    depth = 0
    i = text.find(":", idx)
    if i < 0:
        return (start, start)
    end = start
    lines_seen = 0
    while i < len(text) and lines_seen < 40:
        ch = text[i]
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            if depth == 0:
                end = line_of_offset(text, i)
                break
            depth -= 1
        elif ch == "\n":
            lines_seen += 1
            end = line_of_offset(text, i)
            if depth == 0 and text[i - 1] in ",\n":
                # a scalar value ends at the newline
                pass
        i += 1
    return (start, max(start, end))


def file_ref(path: str, start: int | None = None, end: int | None = None) -> str:
    if start is None:
        return path
    if end is None or end == start:
        return f"{path}#L{start}"
    return f"{path}#L{start}-L{end}"


def format_table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))
    out = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers)) + " |",
           "|" + "|".join("-" * (widths[i] + 2) for i in range(len(headers))) + "|"]
    for row in rows:
        out.append("| " + " | ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)) + " |")
    return "\n".join(out)
