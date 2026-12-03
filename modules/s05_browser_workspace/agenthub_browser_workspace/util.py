"""Small filesystem / time helpers (stdlib only, Python 3.8 compatible)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.I)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def safe_name(value: Any, fallback: str = "item", limit: int = 96) -> str:
    base = _BAD_CHARS.sub("_", str(value or "")).strip().strip(".")
    base = re.sub(r"_+", "_", base)
    if not base:
        base = fallback
    if _RESERVED.match(base):
        base = "_" + base
    if len(base) > limit:
        base = base[:limit]
    return base


def read_json(path: str, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def write_json(path: str, payload: Any) -> str:
    """Atomic JSON write (same volume, replace on success)."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return path


def append_jsonl(path: str, payload: Dict[str, Any]) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def tail_jsonl(path: str, limit: int = 200) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not os.path.isfile(path):
        return rows
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows[-limit:]


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_entry(path: str, base: str, kind: str) -> Dict[str, Any]:
    stat = os.stat(path)
    return {
        "kind": kind,
        "path": path,
        "rel": os.path.relpath(path, base).replace("\\", "/"),
        "bytes": stat.st_size,
        "sha256": sha256_file(path),
        "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
    }


def walk_files(root: str) -> List[str]:
    files: List[str] = []
    for current, _dirs, names in os.walk(root):
        for name in names:
            files.append(os.path.join(current, name))
    return files


def is_inside(path: str, root: str) -> bool:
    try:
        candidate = os.path.realpath(os.path.abspath(path))
        boundary = os.path.realpath(os.path.abspath(root))
    except OSError:
        return False
    return candidate == boundary or candidate.startswith(boundary + os.sep)


def relative_safe(base: str, rel: str) -> Optional[str]:
    """Resolve ``rel`` under ``base``; None when it escapes (traversal)."""
    if not rel or rel.startswith("/") or rel.startswith("\\"):
        rel = rel.lstrip("/\\")
    if ".." in rel.replace("\\", "/").split("/"):
        return None
    candidate = os.path.abspath(os.path.join(base, rel))
    if not is_inside(candidate, base):
        return None
    return candidate


def human_bytes(value: int) -> str:
    units = ["B", "KB", "MB", "GB"]
    size = float(value)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return "%.0f %s" % (size, unit) if unit == "B" else "%.1f %s" % (size, unit)
        size /= 1024
    return "%.1f GB" % size
