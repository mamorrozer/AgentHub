"""Deterministic helpers for the AgentHub V1.4 project-memory module.

Everything in this file is local and deterministic: no network, no model call.
The rest of the package depends only on these primitives so that indexing,
summarising and context packing can be replayed byte-for-byte.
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


# --------------------------------------------------------------------------- json
def canonical_json(payload: Any) -> str:
    """Stable serialisation used for every hash in the module."""
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def pretty_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=False, ensure_ascii=False, indent=2)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path, chunk: int = CHUNK) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def short_sha(digest: str, n: int = 12) -> str:
    return (digest or "")[:n]


# --------------------------------------------------------------------------- paths
def norm_rel(path: str | Path) -> str:
    """Project-relative path with forward slashes, no leading './'."""
    text = str(path).replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def path_key(path: str | Path) -> str:
    """Case-insensitive comparison key (Windows-safe, deterministic on POSIX)."""
    return norm_rel(path).lower()


def real(path: str | Path) -> Path:
    return Path(os.path.realpath(str(path)))


def is_within(root: str | Path, candidate: str | Path) -> bool:
    """True when candidate resolves inside root (guards against ../ and links)."""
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
    return (out or "project")[:maxlen].strip("-") or "project"


def safe_component(text: str) -> str:
    out = re.sub(r"[^a-zA-Z0-9._-]+", "_", (text or "").strip())
    return out.strip("._") or "item"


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
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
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


# --------------------------------------------------------------------------- text
def truncate(text: str, max_chars: int, marker: str = " …[truncated]") -> str:
    text = text or ""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    keep = max(1, max_chars - len(marker))
    return text[:keep].rstrip() + marker


def head(text: str, max_chars: int) -> str:
    """First non-empty, single-line excerpt (used for digests)."""
    for line in (text or "").splitlines():
        line = " ".join(line.split())
        if line:
            return truncate(line, max_chars)
    return ""


WORD_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]{2,}")


def tokens(text: str) -> set[str]:
    """Cheap deterministic tokeniser used by the search ranker."""
    return {t.lower() for t in WORD_RE.findall(text or "") if len(t) > 1}


def contains_ci(haystack: str, needle: str) -> bool:
    return bool(needle) and needle.lower() in (haystack or "").lower()


def indent_block(text: str, prefix: str = "  ") -> str:
    return "\n".join(prefix + line if line else line for line in (text or "").splitlines())


def human_bytes(n: int) -> str:
    n = int(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


def join_sorted(values: Iterable[str], limit: int = 8) -> str:
    vals = [v for v in values if v]
    shown = vals[:limit]
    suffix = f" …(+{len(vals) - len(shown)})" if len(vals) > len(shown) else ""
    return ", ".join(shown) + suffix


# --------------------------------------------------------------------------- lock
class LockTimeout(RuntimeError):
    pass


class FileLock:
    """Portable advisory lock: exclusive create + stale takeover + bounded wait."""

    def __init__(self, path: str | Path, timeout: float = 10.0, stale: float = 120.0):
        self.path = Path(path)
        self.timeout = float(timeout)
        self.stale = float(stale)
        self._owned = False

    def acquire(self) -> "FileLock":
        deadline = time.monotonic() + self.timeout
        self.path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(f"pid={os.getpid()} at={now_iso()}\n")
                self._owned = True
                return self
            except FileExistsError:
                try:
                    age = time.time() - self.path.stat().st_mtime
                except OSError:
                    age = 0.0
                if age > self.stale:
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    continue
                if time.monotonic() >= deadline:
                    raise LockTimeout(f"lock busy after {self.timeout:.1f}s: {self.path}")
                time.sleep(0.05)

    def release(self) -> None:
        if self._owned:
            try:
                self.path.unlink()
            except OSError:
                pass
            self._owned = False

    def __enter__(self) -> "FileLock":
        return self.acquire()

    def __exit__(self, *exc: Any) -> bool:
        self.release()
        return False
