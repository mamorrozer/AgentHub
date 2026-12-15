# -*- coding: utf-8 -*-
"""Baseline computation and comparison.

A baseline is a set of project-relative paths plus the digest over their
(sorted path, sha256) pairs.  Two rules matter:

* the digest is recomputed from disk, never trusted from a label;
* ``declared_digest`` is only a *claim* to compare against, exactly like a
  RESULT field.
"""
from __future__ import annotations

from pathlib import Path

from . import util

SKIP_PARTS = {"__pycache__", ".git", ".venv", ".deps", "node_modules",
              ".mypy_cache", ".pytest_cache"}
MAX_ROWS = 400


class BaselineError(ValueError):
    pass


def resolve_base(batch: dict, name: str) -> Path:
    key = str(name or "release")
    if key == "release":
        value = batch.get("release_root") or str(
            Path(os.environ.get("AGENTHUB_PROJECT_ROOT") or Path.cwd())
            / "release" / "AgentHub_v0.4.0-preview-final" / "AgentHub_v0.4.0-preview")
    elif key == "project":
        value = (batch.get("project_root") or os.environ.get("AGENTHUB_PROJECT_ROOT")
                 or str(Path.cwd()))
    elif key.startswith("abs:"):
        value = key[4:]
    elif Path(key).is_absolute():
        value = key
    else:
        raise BaselineError("unknown baseline root %r (use release/project/abs:)" % name)
    path = Path(value).resolve()
    if not path.is_dir():
        raise BaselineError("baseline root not found: %s" % path)
    return path


def _iter_files(base: Path, rel: str):
    start = base / rel
    if start.is_file():
        yield start
        return
    if start.is_dir():
        for path in sorted(start.rglob("*")):
            if path.is_file() and not (set(path.parts) & SKIP_PARTS):
                yield path
        return
    raise BaselineError("baseline path not found: %s" % start)


def compute(batch: dict, task: dict) -> dict:
    spec = task["baseline"]
    base = resolve_base(batch, spec["root"])
    rows = []
    missing = []
    for rel in spec["paths"]:
        try:
            for path in _iter_files(base, rel):
                rows.append({"path": path.relative_to(base).as_posix(),
                             "sha256": util.sha256_file(path),
                             "bytes": path.stat().st_size})
        except BaselineError as exc:
            missing.append({"path": rel, "reason": str(exc)})
    rows.sort(key=lambda r: r["path"])
    digest = util.digest_manifest(rows)
    return {
        "schema": "aa04.baseline/1",
        "root": str(base),
        "root_kind": spec["root"],
        "paths": spec["paths"],
        "digest": digest,
        "file_count": len(rows),
        "bytes": sum(r["bytes"] for r in rows),
        "files": rows[:MAX_ROWS],
        "files_truncated": max(0, len(rows) - MAX_ROWS),
        "missing_paths": missing,
        "measured_at": util.now_iso(),
        "label": spec.get("label") or "",
    }


def compute_paths(batch: dict, root_kind: str, paths: list) -> dict:
    """Compute a digest over an explicit (root, paths) set."""
    base = resolve_base(batch, root_kind)
    rows, missing = [], []
    for rel in paths:
        try:
            for path in _iter_files(base, rel):
                rows.append({"path": path.relative_to(base).as_posix(),
                             "sha256": util.sha256_file(path),
                             "bytes": path.stat().st_size})
        except BaselineError as exc:
            missing.append({"path": rel, "reason": str(exc)})
    rows.sort(key=lambda r: r["path"])
    return {
        "schema": "aa04.baseline/1",
        "root": str(base),
        "root_kind": root_kind,
        "paths": list(paths),
        "digest": util.digest_manifest(rows),
        "file_count": len(rows),
        "bytes": sum(r["bytes"] for r in rows),
        "files": rows[:MAX_ROWS],
        "files_truncated": max(0, len(rows) - MAX_ROWS),
        "missing_paths": missing,
        "measured_at": util.now_iso(),
    }


def digest_rows(rows: list) -> str:
    """Digest over an observed artifact row list (same rule as a baseline)."""
    return util.digest_manifest([{"path": r["path"], "sha256": r["sha256"]}
                                 for r in rows])


def compare(expected: str, actual: dict) -> dict:
    if not expected:
        return {"status": "NOT_DECLARED", "expected": "", "actual": actual["digest"],
                "match": False}
    return {"status": "MATCH" if expected == actual["digest"] else "MISMATCH",
            "expected": expected, "actual": actual["digest"],
            "match": expected == actual["digest"]}


def drift(pack: dict, batch: dict) -> dict:
    """Recompute the pack baseline now; a changed tree invalidates the pack."""
    task_stub = {"task_id": pack["task_id"],
                 "baseline": {"root": pack["baseline"].get("root_kind")
                              or pack["baseline"]["root"],
                              "paths": pack["baseline"]["paths"]}}
    try:
        actual = compute(batch, task_stub)
    except BaselineError as exc:
        return {"status": "UNRESOLVED", "reason": str(exc)}
    return {
        "status": "MATCH" if actual["digest"] == pack["baseline"]["digest"] else "DRIFT",
        "pack_digest": pack["baseline"]["digest"],
        "current_digest": actual["digest"],
        "file_count": actual["file_count"],
        "root_kind": pack["baseline"].get("root_kind") or pack["baseline"]["root"],
        "paths": list(pack["baseline"]["paths"]),
    }
