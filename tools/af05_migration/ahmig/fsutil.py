# -*- coding: utf-8 -*-
"""Filesystem primitives: hashing, atomic JSON, tree manifests, disk budget.

Deliberately dependency-free.  Every write that matters is temp+replace so a
crash leaves either the old bytes or the new bytes, never half a file.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import stat
import time
import unicodedata
from pathlib import Path

CHUNK = 1 << 20

# Never part of a data-root tree digest: our own audit area and transient files.
EXCLUDE_DIRS = {".ahmig"}
EXCLUDE_SUFFIXES = (".tmp", ".af05-tmp")
EXCLUDE_NAMES = {"Thumbs.db", "desktop.ini"}


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical_json(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def digest_json(payload) -> str:
    return sha256_text(canonical_json(payload))


def read_json(path: str | Path, *, default=None, strict: bool = False):
    path = Path(path)
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except FileNotFoundError:
        if default is not None or not strict:
            return default
        raise
    except (ValueError, OSError):
        if strict:
            raise
        return default


def atomic_write_bytes(path: str | Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name("%s.%d.af05-tmp" % (path.name, os.getpid()))
    with open(temp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)


def atomic_write_json(path: str | Path, payload, *, indent: int = 2) -> None:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=indent)
    atomic_write_bytes(path, (text + "\n").encode("utf-8"))


def atomic_write_text(path: str | Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def norm_key(value: str) -> str:
    """Comparison key for a path: NFC, normpath, case-folded, forward slashes."""
    text = unicodedata.normalize("NFC", str(value))
    text = os.path.normpath(text)
    return os.path.normcase(text).replace("\\", "/")


def rel_posix(root: str | Path, path: str | Path) -> str:
    return os.path.relpath(str(path), str(root)).replace("\\", "/")


def is_within(root: str | Path, candidate: str | Path) -> bool:
    root_k = norm_key(Path(root).resolve())
    cand_k = norm_key(Path(candidate).resolve())
    return cand_k == root_k or cand_k.startswith(root_k.rstrip("/") + "/")


def iter_tree(root: str | Path, *, skip_dirs=None) -> list[Path]:
    """All regular files under root, in stable order, minus audit/temp noise."""
    root = Path(root)
    skip = set(skip_dirs or ()) | EXCLUDE_DIRS
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip)
        for name in sorted(filenames):
            if name in EXCLUDE_NAMES or name.endswith(EXCLUDE_SUFFIXES):
                continue
            path = Path(dirpath) / name
            try:
                if stat.S_ISREG(path.lstat().st_mode):
                    found.append(path)
            except OSError:
                continue
    return found


DERIVED_SIDECARS = ("-shm",)


def tree_manifest(root: str | Path, *, skip_dirs=None) -> dict:
    """Per-file sha256 manifest plus one tree digest.

    ``-shm`` sidecars are excluded: they are SQLite shared-memory derivations
    that cannot be read while a connection holds them and are rebuilt from the
    WAL.  Everything a rollback must restore byte-for-byte is included.
    """
    root = Path(root)
    files = []
    lines = []
    total = 0
    for path in iter_tree(root, skip_dirs=skip_dirs):
        if path.name.endswith(DERIVED_SIDECARS):
            continue
        rel = rel_posix(root, path)
        size = path.stat().st_size
        if path.name.endswith("-wal") and size == 0:
            # An empty WAL holds no frames: byte-equivalent to an absent WAL.
            # SQLite recreates/drops it at will, so it cannot be part of a proof.
            continue
        digest = sha256_file(path)
        files.append({"rel": rel, "size": size, "sha256": digest})
        lines.append("%s\t%d\t%s" % (rel, size, digest))
        total += size
    return {
        "root": str(root),
        "files": files,
        "file_count": len(files),
        "total_bytes": total,
        "tree_digest": sha256_text("\n".join(lines)),
        "computed_at": now_iso(),
    }


def manifest_map(manifest: dict) -> dict:
    return {row["rel"]: row for row in manifest.get("files", [])}


def compare_manifests(left: dict, right: dict) -> dict:
    left_map = manifest_map(left)
    right_map = manifest_map(right)
    added = sorted(set(right_map) - set(left_map))
    removed = sorted(set(left_map) - set(right_map))
    changed = sorted(rel for rel in set(left_map) & set(right_map)
                     if left_map[rel]["sha256"] != right_map[rel]["sha256"])
    return {"added": added, "removed": removed, "changed": changed,
            "identical": not (added or removed or changed)}


def disk_free(path: str | Path) -> int:
    override = os.environ.get("AHMIG_FREE_BYTES_OVERRIDE")
    if override:  # test hook only; documented in RECOVERY_TESTS
        return int(override)
    target = Path(path)
    while not target.exists() and target.parent != target:
        target = target.parent
    usage = shutil.disk_usage(str(target))
    return int(usage.free)


def copy_file(src: str | Path, dst: str | Path, *, verify: bool = True) -> dict:
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    temp = dst.with_name("%s.%d.af05-tmp" % (dst.name, os.getpid()))
    shutil.copy2(src, temp)
    os.replace(temp, dst)
    result = {"rel": dst.name, "size": dst.stat().st_size,
              "sha256": sha256_file(dst)}
    if verify:
        result["source_sha256"] = sha256_file(src)
        result["identical"] = result["sha256"] == result["source_sha256"]
    return result


def remove_file(path: str | Path) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        if exc.errno != errno.ENOENT:
            raise


def makedirs(path: str | Path) -> None:
    Path(path).mkdir(parents=True, exist_ok=True)


def file_state(path: str | Path) -> dict:
    path = Path(path)
    try:
        st = path.stat()
    except FileNotFoundError:
        return {"exists": False}
    return {"exists": True, "size": st.st_size, "sha256": sha256_file(path),
            "mtime": int(st.st_mtime)}
