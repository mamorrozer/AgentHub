# -*- coding: utf-8 -*-
"""Canonical task-bridge identities shared by N02 and N04.

The bridge does not add a scheduler or a queue.  It adds one vocabulary so a
draft received by N02 and a task executed by N04 describe the same thing:

    engineering_id — stable identity of the registered engineering project
    input_digest   — digest of every approved input file (sorted path+sha256)
    task_key       — content idempotency key, identical in N02 and N04
    result schema  — one envelope with the same IDs on both sides

All digests are canonical JSON (sorted keys, no whitespace) and therefore
portable across entry points.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath

BRIDGE_SCHEMA = "agenthub.taskbridge.contract/1"
DRAFT_V2 = "agenthub.n02.task-draft/2"
RESULT_V1 = "agenthub.n02.result/1"
RESULT_V2 = "agenthub.n02.result/2"
TASK_RESULT_SCHEMA = "agenthub.taskbridge.result/1"
INDEX_SCHEMA = "agenthub.taskbridge.result-index/1"

L0_TEMPLATE = "L0_deterministic"

# The exact source directories N04 freezes and hashes.  A workflow draft may
# only declare inputs under these roots; therefore its approved input digest
# and N04's baseline digest are the same value, not two lookalike hashes.
SOURCE_DIRS = ("src", "tests", "docs")
SOURCE_FILES = ("VERSION", "README.md")


def canonical_json(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_source_path(path: str) -> bool:
    parts = PurePosixPath(str(path).replace("\\", "/")).parts
    if not parts:
        return False
    if parts[0] in SOURCE_DIRS:
        return len(parts) >= 2
    return str(path).replace("\\", "/") in SOURCE_FILES


def _source_order(row: dict) -> tuple:
    path = str(row["path"]).replace("\\", "/")
    parts = PurePosixPath(path).parts
    if parts and parts[0] in SOURCE_DIRS:
        return (SOURCE_DIRS.index(parts[0]), path)
    if path in SOURCE_FILES:
        return (len(SOURCE_DIRS) + SOURCE_FILES.index(path), path)
    return (99, path)


def digest_of_files(rows: list[dict]) -> str:
    """N04-compatible source digest: category order, path+sha256, canonical JSON.

    N04's ``hashing.file_manifest`` yields ``src/*`` then ``tests/*`` then
    ``docs/*`` then ``VERSION`` and ``README.md``.  Its ``digest_of_manifest``
    preserves that list order (``sort_keys`` only sorts object keys), so the
    bridge must use the same order rather than a global path sort.
    """
    payload = [{"path": row["path"], "sha256": row["sha256"]}
               for row in sorted(rows, key=_source_order)]
    return sha256_text(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def engineering_id(project_id: str, project_identity: str) -> str:
    return "eng-%s-%s" % (str(project_id), str(project_identity)[:12])


def task_key(input_digest: str, template: str, goal: str,
             owned_files: list, policy_digest: str = "") -> str:
    """Exact N04 ``store.task_key`` formula, kept in one import-free place."""
    payload = {"source": input_digest, "template": template, "goal": goal,
               "owned": sorted(str(p) for p in owned_files)}
    if policy_digest:
        payload["policy"] = str(policy_digest)
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return "tk-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def as_project_rel(path: str) -> str:
    return str(path).replace("\\", "/").strip()
