#!/usr/bin/env python3
"""Gate on tests + privacy, then build a deterministic zip and manifest."""
from __future__ import annotations

import hashlib
import json
import shutil
import time
import zipfile
from pathlib import Path

ROOT = Path.cwd()
RESULTS = ROOT / "results"
RELEASE = ROOT / "release"
DIRS = ("src", "tests", "docs")
FILES = ("VERSION", "README.md")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load(name):
    path = RESULTS / name
    return json.loads(path.read_text(encoding="utf-8-sig"))


def blocked(reasons):
    RELEASE.mkdir(parents=True, exist_ok=True)
    (RESULTS / "package_blocked.json").write_text(
        json.dumps({"schema": "n04.package-blocked/1", "reasons": reasons},
                   ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    print(json.dumps({"status": "BLOCKED", "reasons": reasons}, ensure_ascii=False))
    return 2


def source_files():
    files = []
    for name in DIRS:
        base = ROOT / name
        if base.is_dir():
            files.extend(p for p in sorted(base.rglob("*"))
                         if p.is_file() and "__pycache__" not in p.parts)
    for name in FILES:
        path = ROOT / name
        if path.is_file():
            files.append(path)
    return files


def main() -> int:
    try:
        outcome = load("test_outcome.json")
        privacy = load("privacy_report.json")
        freeze = load("source_freeze.json")
    except Exception as exc:  # noqa: BLE001
        return blocked(["missing gate artifact: %s" % exc])

    reasons = []
    if int(outcome.get("exit_code") or 0) != 0:
        reasons.append("targeted tests exit=%s" % outcome.get("exit_code"))
    if int(outcome.get("failed") or 0) or int(outcome.get("errors") or 0):
        reasons.append("targeted tests failed=%s errors=%s"
                       % (outcome.get("failed"), outcome.get("errors")))
    if not privacy.get("passed"):
        reasons.append("privacy findings=%s" % privacy.get("finding_count"))
    if not freeze.get("digest"):
        reasons.append("source is not frozen")
    if reasons:
        return blocked(reasons)

    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip() or "0.0.0"
    package_dir = RELEASE / "package"
    if package_dir.is_dir():
        shutil.rmtree(package_dir)
    package_dir.mkdir(parents=True)
    entries = []
    for path in source_files():
        rel = path.relative_to(ROOT).as_posix()
        target = package_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        entries.append({"path": rel, "sha256": sha256_file(target),
                        "bytes": target.stat().st_size})

    zip_path = RELEASE / ("agenthub_n04_demo_%s.zip" % version)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for entry in entries:
            info = zipfile.ZipInfo(entry["path"], date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, (package_dir / entry["path"]).read_bytes())

    manifest = {
        "schema": "n04.package-manifest/1",
        "version": version,
        "package": {
            "path": zip_path.relative_to(ROOT).as_posix(),
            "sha256": sha256_file(zip_path),
            "bytes": zip_path.stat().st_size,
            "deterministic_timestamp": "1980-01-01T00:00:00Z",
        },
        "files": entries,
        "file_count": len(entries),
        "source_digest": freeze.get("digest"),
        "gates": {
            "tests": {"exit_code": outcome.get("exit_code"),
                      "ran": outcome.get("ran"),
                      "passed": outcome.get("passed"),
                      "failed": outcome.get("failed"),
                      "log": outcome.get("log_path"),
                      "log_sha256": outcome.get("log_sha256")},
            "privacy": {"passed": privacy.get("passed"),
                        "findings": privacy.get("finding_count"),
                        "report_sha256": sha256_file(RESULTS / "privacy_report.json")},
            "freeze": {"digest": freeze.get("digest"),
                       "file_count": freeze.get("file_count")},
        },
        "github": {"draft_only": True, "push": False,
                   "repository": "TBD-LAB"},
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (RELEASE / "package_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    print(json.dumps({"status": "PACKAGED", "zip": manifest["package"]["path"],
                      "sha256": manifest["package"]["sha256"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
