from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCLUDE_DIRS = {"__pycache__", ".pytest_cache", "dag_state"}
EXCLUDE_FILES = {"manifest.json", "SHA256SUMS.txt", "logs/manifest_build.log"}


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def files():
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        if any(part in EXCLUDE_DIRS for part in path.parts):
            continue
        relative = path.relative_to(ROOT)
        if relative.as_posix() in EXCLUDE_FILES:
            continue
        if path.suffix == ".pyc":
            continue
        yield path, relative.as_posix()


def main():
    records = []
    for path, relative in files():
        records.append({
            "path": relative,
            "sha256": sha256(path),
            "bytes": path.stat().st_size,
        })
    manifest = {
        "schema": "agenthub.task-manifest/1",
        "task": "TASK 28 MULTI-AGENT WORKER ADAPTERS",
        "directory": ROOT.name,
        "status": "TEST_ONLY",
        "production_eligible": False,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "file_count": len(records),
        "files": records,
    }
    (ROOT / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    lines = ["%s  %s" % (record["sha256"], record["path"]) for record in records]
    (ROOT / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("manifest files:", len(records))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
