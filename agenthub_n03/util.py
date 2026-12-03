# -*- coding: utf-8 -*-
"""Small, dependency-free helpers shared by the N03 modules."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def stable_json(document: Any) -> str:
    return json.dumps(document, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def write_json_atomic(path: Path, document: Any) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                                         dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(document, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temp_name, str(path))
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return path


def write_text_atomic(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                                         dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        os.replace(temp_name, str(path))
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return path


def read_text(path: Path, limit: int = 65536) -> str:
    data = Path(path).read_bytes()[:limit]
    return data.decode("utf-8", "replace")


def home() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home())


def env_present(name: str) -> bool:
    """Presence only — the value is never returned to callers."""
    return bool(os.environ.get(name, "").strip())


def env_names_present(names: Iterable[str]) -> dict:
    return {str(name): env_present(str(name)) for name in names}


def redact_path(path: str) -> str:
    """Shorten a path for display; keeps the useful tail, hides user name."""
    text = str(path or "")
    try:
        user = str(home())
    except Exception:  # noqa: BLE001 - display-only
        user = ""
    if user and text.lower().startswith(user.lower()):
        text = "%USERPROFILE%" + text[len(user):]
    return text


_SECRET_HINTS = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|credential|bearer)", re.IGNORECASE)


def is_secret_key(name: str) -> bool:
    return bool(_SECRET_HINTS.search(str(name or "")))


def looks_like_secret(value: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    if text.startswith(("sk-", "sk_", "ghp_", "gho_", "xoxb-", "Bearer ")):
        return True
    return len(text) >= 32 and bool(re.fullmatch(r"[A-Za-z0-9_\-\.]+", text))


def safe_url(value: str) -> str:
    """Keep scheme/host/path only; drop userinfo, query and fragment."""
    text = str(value or "").strip()[:300]
    if not text:
        return ""
    try:
        from urllib.parse import urlsplit, urlunsplit
        parts = urlsplit(text)
        netloc = parts.netloc.rsplit("@", 1)[-1]
        return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    except ValueError:
        return ""


def version_tuple(version: str) -> tuple:
    numbers = re.findall(r"\d+", str(version or ""))
    out = []
    for item in numbers[:4]:
        try:
            out.append(int(item))
        except ValueError:
            out.append(0)
    while len(out) < 4:
        out.append(0)
    return tuple(out)


def first_line(text: str, limit: int = 160) -> str:
    for line in str(text or "").splitlines():
        if line.strip():
            return line.strip()[:limit]
    return ""


def json_or_none(text: str):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def resolve_inside(base: Path, candidate: Path) -> bool:
    try:
        candidate.resolve().relative_to(base.resolve())
        return True
    except (ValueError, OSError):
        return False
