# -*- coding: utf-8 -*-
"""Batch task draft generation.

One requirement manifest becomes a deterministic batch draft:

* task identity and one workspace per task;
* explicit file ownership and dependency edges;
* interface handoff input for every dependent task;
* verification level from the policy (L0/L1/L2);
* topological execution order (dependencies first).

The draft never assigns a task twice: the assignment ledger is the only place
that decides ownership of a task key.
"""
from __future__ import annotations

import json
from pathlib import Path

from n04_workflows import catalog, hashing, ownership, policy, store, verification


class BatchError(ValueError):
    pass


def load_manifest(path) -> dict:
    doc = hashing.read_json(path, {})
    if doc.get("schema") not in (None, "n04.batch/1"):
        raise BatchError("batch manifest schema must be n04.batch/1")
    if not doc.get("tasks"):
        raise BatchError("batch manifest has no tasks")
    return doc


def _source_path(root, manifest: dict) -> Path:
    raw = manifest.get("source") or "source/snapshot_v0"
    path = Path(raw)
    if not path.is_absolute():
        path = Path(root) / path
    if not path.is_dir():
        raise BatchError("source snapshot not found: %s" % path)
    return path.resolve()


def _topological(tasks: list[dict]) -> list[str]:
    ids = {str(t["task_id"]) for t in tasks}
    deps = {str(t["task_id"]): set(t.get("depends_on") or []) for t in tasks}
    for task_id, parents in deps.items():
        unknown = parents - ids
        if unknown:
            raise BatchError("%s depends on unknown task(s) %s"
                             % (task_id, sorted(unknown)))
    order = []
    remaining = dict(deps)
    while remaining:
        ready = sorted(task_id for task_id, parents in remaining.items()
                       if not parents)
        if not ready:
            raise BatchError("dependency cycle: %s" % sorted(remaining))
        for task_id in ready:
            order.append(task_id)
            remaining.pop(task_id)
        for parents in remaining.values():
            parents.difference_update(ready)
    return order


def draft(root, manifest_path) -> dict:
    root = Path(root).resolve()
    manifest = load_manifest(manifest_path)
    source = _source_path(root, manifest)
    source_digest = hashing.tree_digest(source)["digest"]
    batch_id = str(manifest.get("batch_id") or "BATCH")
    tasks = []
    for raw in manifest["tasks"]:
        template = str(raw.get("template") or "")
        if template not in catalog.BUILDERS:
            raise BatchError("unknown template %r" % template)
        goal = str(raw.get("goal")
                   or (catalog.TEMPLATES.get(template) or {}).get("summary")
                   or "repair acceptance probe")
        owned = [str(p).replace("\\", "/") for p in raw.get("owned_files") or []]
        level = verification.evaluate({
            "kind": raw.get("kind") or ("fix" if template == "A_quick_fix" else "build"),
            "file_write": True,
            "risk": raw.get("risk") or ("high" if template == "D_release" else "low"),
            "flags": raw.get("flags") or [],
            "permissions": raw.get("permissions"),
            "budget": raw.get("budget"),
            "privacy": raw.get("privacy") or (template == "D_release"),
            "release": template == "D_release",
            "read_only": False,
        })
        workflow = catalog.build(template, goal)
        verification.enforce(level, workflow, template)
        policy_digest = policy.template_digest(template)
        task_key = store.task_key(source_digest, template, goal, owned,
                                  policy=policy_digest)
        task = {
            "schema": "n04.task-draft/1",
            "batch_id": batch_id,
            "task_id": str(raw.get("task_id") or ""),
            "requirement_id": str(raw.get("requirement_id") or ""),
            "template": template,
            "goal": goal,
            "kind": raw.get("kind") or "build",
            "risk": raw.get("risk") or ("high" if template == "D_release" else "low"),
            "owned_files": owned,
            "depends_on": [str(d) for d in raw.get("depends_on") or []],
            "interface": str(raw.get("interface") or ""),
            "repair": raw.get("repair") or {},
            "known_limitations": list(raw.get("known_limitations") or []),
            "verification_level": level["level"],
            "verification": level,
            "independent_review_required": level["independent_review_required"],
            "workspace": "tasks/%s" % raw.get("task_id"),
            "identity_key": task_key,
            "task_key": task_key,
            "policy_digest": policy_digest,
            "input_digest": source_digest,
            "engineering_id": raw.get("engineering_id") or "",
            "n02_task_id": raw.get("n02_task_id") or "",
            "source_digest": source_digest,
            "status": "DRAFT",
        }
        if not task["task_id"]:
            raise BatchError("task without task_id")
        tasks.append(task)
    if len({t["task_id"] for t in tasks}) != len(tasks):
        raise BatchError("duplicate task_id in batch")
    ownership.validate_batch(tasks)
    order = _topological(tasks)
    draft_doc = {
        "schema": "n04.batch-draft/1",
        "batch_id": batch_id,
        "name": manifest.get("name") or batch_id,
        "source": str(source),
        "source_digest": source_digest,
        "tasks": tasks,
        "order": order,
        "created_at": hashing.now(),
        "notes": manifest.get("notes") or "",
    }
    target = root / "drafts" / ("%s.json" % batch_id)
    hashing.write_json(target, draft_doc)
    return draft_doc


def load(root, batch_id: str) -> dict:
    path = Path(root) / "drafts" / ("%s.json" % batch_id)
    if not path.is_file():
        raise BatchError("batch draft not found: %s" % path)
    return hashing.read_json(path, {})


def task_by_id(draft_doc: dict, task_id: str) -> dict:
    for task in draft_doc.get("tasks") or []:
        if str(task.get("task_id")) == str(task_id):
            return task
    raise BatchError("unknown task %r in batch %s"
                     % (task_id, draft_doc.get("batch_id")))
