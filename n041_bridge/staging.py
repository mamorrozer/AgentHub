# -*- coding: utf-8 -*-
"""Materialize the approved N02 inputs as an N04 frozen source snapshot.

The staging tree contains exactly the files the local approval bound, at the
same relative paths.  N04's ``tree_digest`` hashes only ``src/ tests/ docs/
VERSION README.md``; the N02 workflow rule rejects any input outside those
roots, so the N02 ``input_digest`` and N04's baseline digest are the same value
rather than two hashes that merely look alike.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from n04_workflows import hashing

from . import contract


class StagingError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def _sha(path: Path) -> str:
    return hashing.sha256_file(path)


def source_root(config, task: dict) -> Path:
    return (Path(config.workflow_root) / "source" / str(task["task_key"])
            / "snapshot_v0")


def materialize(config, task: dict) -> dict:
    root = source_root(config, task)
    content_root = Path(config.project_root(task["project_id"])) / "files"
    rows = []
    for item in task.get("allowed_files") or []:
        rel = str(item["path"])
        if not contract.is_source_path(rel):
            raise StagingError("WORKFLOW_INPUT_OUTSIDE_SOURCE",
                               "workflow input %r is outside src/tests/docs/VERSION/README.md"
                               % rel)
        source = content_root / rel
        if not source.is_file():
            raise StagingError("INPUT_MISSING", "approved input vanished: %s" % rel)
        actual = _sha(source)
        if actual != item["sha256"]:
            raise StagingError("INPUT_CHANGED",
                               "approved input bytes changed: %s" % rel)
        rows.append({"path": rel, "sha256": actual, "size": source.stat().st_size})

    digest = contract.digest_of_files(rows)
    if digest != task["input_digest"]:
        raise StagingError("INPUT_DIGEST_MISMATCH",
                           "approved input digest does not match the task record")

    manifest = {"schema": "n041.staging/1", "task_id": task["task_id"],
                "task_key": task["task_key"], "input_digest": digest,
                "files": rows}
    manifest_path = root.parent / "input_manifest.json"

    if root.exists():
        # Never delete or rewrite an existing staged tree silently.  Verify it
        # is byte-identical; a mismatch means the cache is stale/unsafe.
        for row in rows:
            target = root / row["path"]
            if not target.is_file() or _sha(target) != row["sha256"]:
                raise StagingError("STAGING_CONFLICT",
                                   "staged input differs: %s" % row["path"])
        actual = hashing.tree_digest(root)["digest"]
        if actual != digest:
            raise StagingError("STAGING_DIGEST_MISMATCH",
                               "staged tree digest %s != approved %s" % (actual, digest))
        return {"root": str(root), "digest": digest, "files": rows,
                "created": False, "manifest": str(manifest_path)}

    root.mkdir(parents=True, exist_ok=True)
    for row in rows:
        source = content_root / row["path"]
        target = root / row["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        if _sha(target) != row["sha256"]:
            raise StagingError("STAGING_COPY_MISMATCH",
                               "staged copy differs: %s" % row["path"])
    actual = hashing.tree_digest(root)["digest"]
    if actual != digest:
        raise StagingError("STAGING_DIGEST_MISMATCH",
                           "staged tree digest %s != approved %s" % (actual, digest))
    hashing.write_json(manifest_path, manifest)
    return {"root": str(root), "digest": digest, "files": rows,
            "created": True, "manifest": str(manifest_path)}
