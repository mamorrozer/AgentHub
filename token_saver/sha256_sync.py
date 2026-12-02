"""Authoritative-source <-> deployment-copy SHA-256 sync tool.

RC1.2 requirement: a single tool that can (a) produce a SHA-256 manifest for
the authoritative ``token_saver/`` tree, (b) compare it with a deployment
copy, and (c) copy missing/changed files without ever deleting anything.

Historical copies are evidence and must not be removed.  ``sync --apply``
therefore only copies; it never prunes ``extra`` files.  Every run can emit a
machine-readable report for the release evidence folder.

Usage:
    python token_saver/sha256_sync.py manifest <root> --out manifest.json
    python token_saver/sha256_sync.py compare <source> <deployment> [--out cmp.json]
    python token_saver/sha256_sync.py sync <source> <deployment> [--apply] [--out report.json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Optional

SCHEMA = "agenthub.token-saver.sha256-sync/1"
EXCLUDE_DIRS = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".venv", "venv", "node_modules"}
EXCLUDE_SUFFIXES = {".pyc", ".pyo"}


def _iter_files(root: Path) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDE_DIRS)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix.lower() in EXCLUDE_SUFFIXES:
                continue
            yield path


def _rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_manifest(root: Any) -> Dict[str, Any]:
    root_path = Path(root).resolve()
    if not root_path.is_dir():
        raise ValueError("not a directory: %s" % root_path)
    files: Dict[str, Dict[str, Any]] = {}
    total = 0
    for path in _iter_files(root_path):
        rel = _rel(root_path, path)
        size = path.stat().st_size
        files[rel] = {"sha256": file_sha256(path), "size": size}
        total += size
    return {
        "schema": SCHEMA,
        "kind": "manifest",
        "root": str(root_path),
        "file_count": len(files),
        "total_bytes": total,
        "files": files,
        "excluded_dirs": sorted(EXCLUDE_DIRS),
        "excluded_suffixes": sorted(EXCLUDE_SUFFIXES),
    }


def compare(source: Any, deployment: Any) -> Dict[str, Any]:
    src = Path(source).resolve()
    dst = Path(deployment).resolve()
    src_manifest = build_manifest(src)
    dst_manifest = build_manifest(dst)
    src_files = src_manifest["files"]
    dst_files = dst_manifest["files"]
    missing = sorted(set(src_files) - set(dst_files))
    extra = sorted(set(dst_files) - set(src_files))
    changed = sorted(
        name for name in set(src_files) & set(dst_files)
        if src_files[name]["sha256"] != dst_files[name]["sha256"]
    )
    same = sorted(
        name for name in set(src_files) & set(dst_files)
        if src_files[name]["sha256"] == dst_files[name]["sha256"]
    )
    return {
        "schema": SCHEMA,
        "kind": "compare",
        "source": str(src),
        "deployment": str(dst),
        "source_file_count": src_manifest["file_count"],
        "deployment_file_count": dst_manifest["file_count"],
        "same_count": len(same),
        "missing_in_deployment": missing,
        "changed": changed,
        "extra_in_deployment": extra,
        "extra_policy": "PRESERVE_NOT_DELETE",
        "in_sync": not missing and not changed,
    }


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".sha256sync-", dir=str(dst.parent))
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def sync(source: Any, deployment: Any, *, apply: bool = False) -> Dict[str, Any]:
    """Copy missing/changed files from source to deployment; never delete."""
    src = Path(source).resolve()
    dst = Path(deployment).resolve()
    before = compare(src, dst)
    copied: List[str] = []
    failed: List[str] = []
    if apply:
        for rel in before["missing_in_deployment"] + before["changed"]:
            src_file = src / PurePosixPath(rel)
            dst_file = dst / rel.replace("/", os.sep)
            try:
                _atomic_copy(src_file, dst_file)
                copied.append(rel)
            except OSError as exc:
                failed.append("%s: %s" % (rel, exc))
    after = compare(src, dst) if apply else before
    report = {
        "schema": SCHEMA,
        "kind": "sync",
        "source": str(src),
        "deployment": str(dst),
        "apply": bool(apply),
        "copied": copied,
        "failed": failed,
        "extra_in_deployment": before["extra_in_deployment"],
        "extra_policy": "PRESERVE_NOT_DELETE",
        "before": {k: before[k] for k in (
            "same_count", "missing_in_deployment", "changed", "extra_in_deployment", "in_sync")},
        "after": {k: after[k] for k in (
            "same_count", "missing_in_deployment", "changed", "extra_in_deployment", "in_sync")},
    }
    return report


def write_json(doc: Dict[str, Any], out: Any) -> str:
    path = Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    return str(path.resolve())


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_manifest = sub.add_parser("manifest")
    p_manifest.add_argument("root")
    p_manifest.add_argument("--out")
    p_compare = sub.add_parser("compare")
    p_compare.add_argument("source")
    p_compare.add_argument("deployment")
    p_compare.add_argument("--out")
    p_sync = sub.add_parser("sync")
    p_sync.add_argument("source")
    p_sync.add_argument("deployment")
    p_sync.add_argument("--apply", action="store_true")
    p_sync.add_argument("--out")
    args = parser.parse_args(argv)

    if args.command == "manifest":
        doc = build_manifest(args.root)
    elif args.command == "compare":
        doc = compare(args.source, args.deployment)
    else:
        doc = sync(args.source, args.deployment, apply=args.apply)
    if args.out:
        write_json(doc, args.out)
    print(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True))
    if args.command == "compare":
        return 0 if doc.get("in_sync") else 1
    if args.command == "sync":
        return 0 if doc.get("after", {}).get("in_sync") or not args.apply else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
