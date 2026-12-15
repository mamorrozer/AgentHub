#!/usr/bin/env python3
"""Freeze the source tree: hash every file, then mark it read-only."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import time
from pathlib import Path

ROOT = Path.cwd()
DIRS = ("src", "tests", "docs")
FILES = ("VERSION", "README.md")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest() -> list[dict]:
    rows = []
    for name in DIRS:
        base = ROOT / name
        for path in sorted(base.rglob("*")) if base.is_dir() else []:
            if path.is_file() and "__pycache__" not in path.parts:
                rows.append(row(path))
    for name in FILES:
        path = ROOT / name
        if path.is_file():
            rows.append(row(path))
    return rows


def row(path: Path) -> dict:
    return {"path": path.relative_to(ROOT).as_posix(),
            "sha256": sha256_file(path), "bytes": path.stat().st_size}


def main() -> int:
    rows = manifest()
    payload = json.dumps([{"path": r["path"], "sha256": r["sha256"]} for r in rows],
                         sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    frozen = []
    for row_item in rows:
        path = ROOT / row_item["path"]
        try:
            os.chmod(path, stat.S_IREAD)
            frozen.append(row_item["path"])
        except OSError:
            pass
    doc = {
        "schema": "n04.source-freeze/1",
        "digest": digest,
        "file_count": len(rows),
        "files": rows,
        "frozen_files": frozen,
        "read_only": True,
        "frozen_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "note": "hash first, then read-only; any later edit breaks the digest",
    }
    out = ROOT / "results"
    out.mkdir(parents=True, exist_ok=True)
    (out / "source_freeze.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    print(json.dumps({"digest": digest, "files": len(rows)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
