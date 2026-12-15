# -*- coding: utf-8 -*-
"""Deterministic helpers shared by every devops module.

All hashes are computed from disk.  Nothing in this module touches a network,
a model, or a user credential.
"""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import subprocess
import time
import uuid
from pathlib import Path

# Directories that are never part of a source baseline or a release payload.
EXCLUDED_DIRS = {
    ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".venv", "venv", "node_modules", ".agenthub_personal", "var", "dist",
    "build", "wheels", "site-packages", ".idea", ".vscode",
}

DEFAULT_BASELINE_ITEMS = ("src", "tests", "docs", "VERSION", "README.md")


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def stamp() -> str:
    return time.strftime("%Y%m%d%H%M%S", time.gmtime())


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path, default=None):
    try:
        with Path(path).open("r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (OSError, ValueError, UnicodeDecodeError):
        return {} if default is None else default


def write_json(path, payload) -> Path:
    """Atomic JSON write with a short retry window (Windows-safe)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp-" + uuid.uuid4().hex[:6])
    with temp.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    for _ in range(60):
        try:
            os.replace(temp, target)
            return target
        except PermissionError:
            time.sleep(0.01)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    try:
        temp.unlink()
    except OSError:
        pass
    return target


def write_text(path, text: str) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\n")
    return target


def norm_rel(path) -> str:
    """Project-relative POSIX path; rejects absolute and escaping paths."""
    value = str(path or "").replace("\\", "/").strip()
    while value.startswith("./"):
        value = value[2:]
    if not value:
        raise ValueError("empty path")
    if value.startswith("/") or re.match(r"^[a-zA-Z]:", value):
        raise ValueError("path must be project-relative: %r" % path)
    parts = [part for part in value.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise ValueError("path escapes the project: %r" % path)
    return "/".join(parts)


def safe_join(root, rel) -> Path:
    root = Path(root).resolve()
    target = (root / norm_rel(rel)).resolve()
    if root != target and root not in target.parents:
        raise ValueError("path escapes the project: %r" % rel)
    return target


def ensure_dir(path) -> Path:
    target = Path(path)
    target.mkdir(parents=True, exist_ok=True)
    return target


def _excluded(rel: str) -> bool:
    return any(part in EXCLUDED_DIRS for part in rel.split("/"))


def iter_files(root, items=DEFAULT_BASELINE_ITEMS) -> list:
    """Deterministic source-file list for a baseline scope."""
    root = Path(root)
    rows = []
    for item in items:
        base = root / item
        if base.is_dir():
            for path in sorted(base.rglob("*")):
                if not path.is_file():
                    continue
                rel = path.relative_to(root).as_posix()
                if _excluded(rel):
                    continue
                rows.append(rel)
        elif base.is_file():
            rows.append(base.relative_to(root).as_posix())
    return sorted(rows)


def manifest(root, items=DEFAULT_BASELINE_ITEMS) -> list:
    root = Path(root).resolve()
    rows = []
    for rel in iter_files(root, items):
        path = root / rel
        rows.append({"path": rel, "sha256": sha256_file(path),
                     "bytes": path.stat().st_size})
    return rows


def digest_of(rows: list) -> str:
    payload = [{"path": row["path"], "sha256": row["sha256"]} for row in rows]
    return sha256_text(json.dumps(payload, sort_keys=True, ensure_ascii=False))


def baseline(root, items=DEFAULT_BASELINE_ITEMS, *, label: str = "") -> dict:
    rows = manifest(root, items)
    return {"schema": "s09.baseline/1", "root": str(Path(root).resolve()),
            "label": label or Path(root).name,
            "items": list(items), "digest": digest_of(rows),
            "file_count": len(rows), "files": rows, "measured_at": now()}


def hashes_of(root, files: list) -> dict:
    root = Path(root)
    return {rel: (sha256_file(root / rel) if (root / rel).is_file() else "")
            for rel in files}


def run(command, cwd, timeout=120) -> dict:
    """Run a real subprocess; returns a JSON-friendly record."""
    started = time.monotonic()
    try:
        proc = subprocess.run([str(part) for part in command], cwd=str(cwd),
                              capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        return {"command": [str(part) for part in command],
                "cwd": str(cwd), "exit_code": proc.returncode,
                "stdout": proc.stdout or "", "stderr": proc.stderr or "",
                "duration_s": round(time.monotonic() - started, 3),
                "timed_out": False}
    except subprocess.TimeoutExpired as exc:
        return {"command": [str(part) for part in command], "cwd": str(cwd),
                "exit_code": -1, "stdout": str(exc.stdout or ""),
                "stderr": str(exc.stderr or ""),
                "duration_s": round(time.monotonic() - started, 3),
                "timed_out": True}


def tail(text: str, lines: int = 12) -> str:
    rows = [row for row in str(text or "").splitlines() if row.strip()]
    return "\n".join(rows[-lines:])


def slug(text: str) -> str:
    value = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(text or "")).strip("-")
    return value.lower() or "item"


def short(value, size: int = 12) -> str:
    return str(value or "")[:size]


def bump_patch_id(patch_id: str) -> str:
    match = re.match(r"^(.+)[-_]v(\d+)$", str(patch_id))
    if not match:
        return "%s_v2" % patch_id
    return "%s_v%d" % (match.group(1), int(match.group(2)) + 1)


def to_posix(path) -> str:
    return Path(path).as_posix()


def relative(root, path) -> str:
    return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()


def is_inside(root, path) -> bool:
    root = Path(root).resolve()
    target = Path(path).resolve()
    return target == root or root in target.parents


def join_rel(*parts) -> str:
    return posixpath.join(*[str(part).replace("\\", "/") for part in parts])
