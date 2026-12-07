# -*- coding: utf-8 -*-
"""Deterministic helpers: hashing, atomic JSON, relative paths, excerpts."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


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


def canonical_json(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def digest_of(payload) -> str:
    return sha256_text(canonical_json(payload))


def digest_manifest(rows: list[dict]) -> str:
    """Same rule as N04: sorted (path, sha256) pairs, canonical JSON."""
    payload = [{"path": str(r["path"]), "sha256": str(r["sha256"])}
               for r in sorted(rows, key=lambda r: str(r["path"]))]
    return digest_of(payload)


def read_json(path, default=None):
    try:
        with Path(path).open("r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def write_json(path, payload, *, sort_keys: bool = True) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp-" + uuid.uuid4().hex[:6])
    with temp.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2,
                  sort_keys=sort_keys)
        handle.write("\n")
    for _ in range(60):
        try:
            os.replace(temp, target)
            return target
        except PermissionError:
            time.sleep(0.01)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2,
                  sort_keys=sort_keys)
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


def append_jsonl(path, payload) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        handle.write("\n")
    return target


def read_jsonl(path) -> list[dict]:
    rows = []
    try:
        with Path(path).open("r", encoding="utf-8-sig") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return []
    return rows


def short(value, size: int = 12) -> str:
    text = str(value or "")
    return text[:size]


def slug(value, maxlen: int = 48) -> str:
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or "").strip())
    text = text.strip("-.")
    return (text or "item")[:maxlen]


def truncate(text, limit: int) -> str:
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[:max(0, limit - 3)].rstrip() + "..."


def norm_rel(value) -> str:
    text = str(value or "").replace("\\", "/").strip()
    while text.startswith("./"):
        text = text[2:]
    return text


class UnsafePath(ValueError):
    pass


def assert_safe_rel(value: str, *, where: str = "path") -> str:
    rel = norm_rel(value)
    if not rel:
        raise UnsafePath("%s: empty path" % where)
    if rel.startswith("/"):
        raise UnsafePath("%s: absolute path not allowed: %r" % (where, value))
    if ":" in rel:
        raise UnsafePath("%s: drive path not allowed: %r" % (where, value))
    parts = rel.split("/")
    if any(part in ("..", "") for part in parts):
        raise UnsafePath("%s: unsafe segment in %r" % (where, value))
    return rel


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
FORBIDDEN_SEGMENTS = ("..",)


def is_sha256(value) -> bool:
    return bool(SHA256_RE.match(str(value or "").strip().lower()))


def is_absolute(value) -> bool:
    text = str(value or "").replace("\\", "/").strip()
    if not text:
        return False
    if text.startswith("/") or text.startswith("~"):
        return True
    return bool(re.match(r"^[A-Za-z]:/", text))


def has_escape(value) -> bool:
    """True when the path tries to leave its namespace (.., drive, abs)."""
    text = str(value or "").replace("\\", "/").strip()
    if is_absolute(text):
        return True
    return any(part == ".." for part in text.split("/"))


def to_project_rel(value, project_root) -> dict:
    """Normalise an *observed* path to project-relative, or refuse it.

    Absolute paths are accepted only when they resolve inside the project
    root; everything else is a refusal with a reason code, never a guess.
    """
    raw = str(value or "").strip()
    rel = raw.replace("\\", "/")
    if not raw:
        return {"ok": False, "code": "EMPTY_PATH", "rel": "", "raw": raw}
    if rel.startswith("release:") or rel.startswith("release/"):
        return {"ok": False, "code": "RELEASE_PATH", "rel": norm_rel(rel),
                "raw": raw}
    if has_escape(raw) and not is_absolute(raw):
        return {"ok": False, "code": "PATH_ESCAPE", "rel": "", "raw": raw}
    if is_absolute(raw):
        candidate = Path(raw)
        if not is_under(candidate, Path(project_root)):
            return {"ok": False, "code": "PATH_OUTSIDE_PROJECT", "rel": "",
                    "raw": raw}
        rel = candidate.resolve().relative_to(
            Path(project_root).resolve()).as_posix()
    try:
        rel = assert_safe_rel(rel, where="observed artifact")
    except UnsafePath as exc:
        return {"ok": False, "code": "PATH_UNSAFE", "rel": "", "raw": str(exc)}
    return {"ok": True, "code": "", "rel": rel, "raw": raw}


def resolve(base, rel: str) -> Path:
    return (Path(base) / assert_safe_rel(rel)).resolve()


def is_under(path: Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def excerpt(path, max_chars: int = 600, max_lines: int = 12) -> dict:
    """A bounded locating excerpt; never a full-file paste."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"text": "", "lines": 0, "chars": 0, "truncated": False}
    total_lines = text.count("\n") + (1 if text else 0)
    lines = text.splitlines()[:max_lines]
    body = "\n".join(lines)
    truncated = len(body) > max_chars or total_lines > len(lines)
    return {"text": body[:max_chars], "lines": len(lines),
            "chars": len(body[:max_chars]), "total_lines": total_lines,
            "truncated": truncated}


def char_count_file(path) -> int:
    try:
        return len(Path(path).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return 0


def fnmatch_any(patterns, rel: str) -> bool:
    import fnmatch
    rel = norm_rel(rel)
    for pattern in patterns or []:
        pat = norm_rel(pattern)
        if not pat:
            continue
        if fnmatch.fnmatch(rel, pat):
            return True
        # "dir/**" also covers "dir" itself
        if pat.endswith("/**") and rel == pat[:-3]:
            return True
    return False


def prefix_of(pattern: str) -> str:
    pat = norm_rel(pattern)
    for marker in ("/**", "/*"):
        if pat.endswith(marker):
            return pat[: -len(marker)]
    return pat
