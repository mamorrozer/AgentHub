# -*- coding: utf-8 -*-
"""Deterministic hashing helpers: source digest, run id, artifact hash.

A digest is over sorted relative paths and their SHA-256, so two trees with the
same content produce the same digest on any machine and in any order.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from pathlib import Path

SOURCE_DIRS = ("src", "tests", "docs")
SOURCE_FILES = ("VERSION", "README.md")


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


def _iter_source_files(root: Path):
    for name in SOURCE_DIRS:
        base = root / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                yield path
    for name in SOURCE_FILES:
        path = root / name
        if path.is_file():
            yield path


def file_manifest(root, dirs=SOURCE_DIRS, files=SOURCE_FILES) -> list[dict]:
    root = Path(root).resolve()
    rows = []
    for name in dirs:
        base = root / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                rows.append(_row(root, path))
    for name in files:
        path = root / name
        if path.is_file():
            rows.append(_row(root, path))
    return rows


def _row(root: Path, path: Path) -> dict:
    return {"path": path.relative_to(root).as_posix(),
            "sha256": sha256_file(path),
            "bytes": path.stat().st_size}


def digest_of_manifest(rows: list[dict]) -> str:
    payload = json.dumps([{"path": r["path"], "sha256": r["sha256"]} for r in rows],
                         sort_keys=True, ensure_ascii=False)
    return sha256_text(payload)


def tree_digest(root, dirs=SOURCE_DIRS, files=SOURCE_FILES) -> dict:
    rows = file_manifest(root, dirs=dirs, files=files)
    return {"schema": "n04.source-digest/1",
            "root": str(Path(root).resolve()),
            "digest": digest_of_manifest(rows),
            "file_count": len(rows),
            "files": rows,
            "measured_at": now()}


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def new_run_id(batch_id: str, task_id: str) -> str:
    stamp = time.strftime("%Y%m%d%H%M%S", time.gmtime())
    return "n04-%s-%s-%s-%s" % (str(batch_id), str(task_id), stamp,
                                uuid.uuid4().hex[:6])


def write_json(path, payload) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp-" + uuid.uuid4().hex[:6])
    with temp.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    for attempt in range(60):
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


def read_json(path, default=None):
    try:
        with Path(path).open("r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (OSError, ValueError, UnicodeDecodeError):
        return {} if default is None else default
