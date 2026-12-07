# -*- coding: utf-8 -*-
"""Batch manifest loading and normalisation.

A manifest is a *specification of a hand-off*, not a task ledger.  It may only
reference tasks that already exist in the engineering backlog; AA04 does not
create tasks, approve them or dispatch them.

Two modes exist per task:

``dispatch``  the task has not started.  ``owned_files`` is the only writable
              region and must not cover the task's own inputs or baseline.

``backfill``  the task already finished.  ``observed_scope`` is a *read*
              region; the pack carries no write authority at all.  Declaring
              ``owned_files`` here cannot create permission.
"""
from __future__ import annotations

from pathlib import Path

from . import SCHEMA_BATCH, MODES, util

TEMPLATES = ("A_quick_fix", "B_parallel_dev", "C_software_testing", "D_release")
RISKS = ("low", "medium", "high", "critical")
PRIORITIES = ("P0", "P1", "P2", "P3")
EXTERNAL_STATES = ("VERIFIED_PRESENT", "ACKNOWLEDGED", "OPEN")
INTERNAL_STATUSES = ("COMPLETED", "PARTIAL", "BLOCKED", "NOT_RUN", "DONE")
ADAPT_KEYS = ("source_schema", "status_field", "status_map", "artifact_fields",
              "artifact_paths", "path_root", "expand_dirs", "run_id_field",
              "open_items_field", "limitations_field", "tests_field", "notes",
              "evidence_note")
SNAPSHOT_KEYS = ("result_path", "result_sha256", "baseline_digest", "run_id",
                 "label")


class ManifestError(ValueError):
    pass


def _is_release_path(pattern: str) -> bool:
    rel = util.norm_rel(pattern)
    if rel == "release" or rel.startswith("release/") or rel.startswith("release:"):
        return True
    # An absolute path is a release path when one of its segments is "release".
    parts = [part for part in rel.split("/") if part]
    return bool(parts) and bool(re.match(r"^[a-z]:$", parts[0])) and "release" in parts


def _scope_too_broad(pattern: str) -> bool:
    rel = util.norm_rel(pattern)
    prefix = util.prefix_of(rel)
    if prefix in ("", ".", "**", "*", "lab"):
        return True
    return not prefix.startswith("lab/")


def _adapt(raw, task_id: str) -> dict | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ManifestError("%s: adapt must be an object" % task_id)
    unknown = sorted(set(raw) - set(ADAPT_KEYS))
    if unknown:
        raise ManifestError("%s: unknown adapt key(s) %s" % (task_id, unknown))
    status_map = dict(raw.get("status_map") or {})
    for key, value in status_map.items():
        if str(value).upper() not in INTERNAL_STATUSES:
            raise ManifestError("%s: adapt status_map[%r]=%r is not an internal "
                                "status" % (task_id, key, value))
    status_map = {str(k).upper(): str(v).upper() for k, v in status_map.items()}
    path_root = str(raw.get("path_root") or "workspace")
    if path_root not in ("workspace", "project"):
        raise ManifestError("%s: adapt.path_root must be workspace|project" % task_id)
    fields = [str(item) for item in (raw.get("artifact_fields") or
                                     ["deliverables", "artifacts", "changed_files"])]
    return {
        "source_schema": str(raw.get("source_schema") or ""),
        "status_field": str(raw.get("status_field") or "status"),
        "status_map": status_map,
        "artifact_fields": fields,
        "artifact_paths": [str(item) for item in (raw.get("artifact_paths") or [])],
        "path_root": path_root,
        "expand_dirs": bool(raw.get("expand_dirs", True)),
        "run_id_field": str(raw.get("run_id_field") or "run_id"),
        "open_items_field": str(raw.get("open_items_field") or "open_items"),
        "limitations_field": str(raw.get("limitations_field") or "limitations"),
        "tests_field": str(raw.get("tests_field") or "tests"),
        "notes": str(raw.get("notes") or ""),
        "evidence_note": str(raw.get("evidence_note") or ""),
    }


def _snapshot(raw, task_id: str) -> dict | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ManifestError("%s: snapshot must be an object" % task_id)
    unknown = sorted(set(raw) - set(SNAPSHOT_KEYS))
    if unknown:
        raise ManifestError("%s: unknown snapshot key(s) %s" % (task_id, unknown))
    result_path = util.assert_safe_rel(raw.get("result_path") or "",
                                       where="%s snapshot" % task_id)
    declared = str(raw.get("result_sha256") or "")
    if declared and not util.is_sha256(declared):
        raise ManifestError("%s: snapshot.result_sha256 is not sha256" % task_id)
    baseline_digest = str(raw.get("baseline_digest") or "")
    if baseline_digest and not util.is_sha256(baseline_digest):
        raise ManifestError("%s: snapshot.baseline_digest is not sha256" % task_id)
    return {"result_path": result_path, "result_sha256": declared,
            "baseline_digest": baseline_digest,
            "run_id": util.slug(raw.get("run_id") or "run", maxlen=64),
            "label": str(raw.get("label") or "")}


def _task(raw: dict, batch: dict, index: int) -> dict:
    task_id = str(raw.get("task_id") or "").strip()
    if not task_id:
        raise ManifestError("task[%d] has no task_id" % index)
    if not util.assert_safe_rel(task_id, where="task_id") == task_id:
        raise ManifestError("task_id is not a safe token: %r" % task_id)
    template = str(raw.get("template") or "B_parallel_dev")
    if template not in TEMPLATES:
        raise ManifestError("%s: unknown template %r" % (task_id, template))
    risk = str(raw.get("risk") or "medium").lower()
    if risk not in RISKS:
        raise ManifestError("%s: unknown risk %r" % (task_id, risk))
    priority = str(raw.get("priority") or "P1").upper()
    if priority not in PRIORITIES:
        raise ManifestError("%s: unknown priority %r" % (task_id, priority))

    mode = str(raw.get("mode") or "dispatch").lower()
    if mode not in MODES:
        raise ManifestError("%s: unknown mode %r (use dispatch/backfill)"
                            % (task_id, mode))

    owned = []
    for pattern in raw.get("owned_files") or []:
        rel = util.assert_safe_rel(pattern, where="%s owned_files" % task_id)
        if _is_release_path(rel):
            raise ManifestError("%s: owned pattern %r is inside the release tree; "
                                "the release tree is never writable"
                                % (task_id, rel))
        owned.append(rel)

    workspace = str(raw.get("workspace") or "").strip()
    if workspace:
        workspace = util.assert_safe_rel(workspace, where="%s workspace" % task_id)
        if _is_release_path(workspace):
            raise ManifestError("%s: workspace is inside the release tree" % task_id)

    scope = []
    for pattern in raw.get("observed_scope") or []:
        rel = util.assert_safe_rel(pattern, where="%s observed_scope" % task_id)
        if _is_release_path(rel):
            raise ManifestError("%s: observed_scope %r is the release tree (never a "
                                "task delivery region)" % (task_id, rel))
        if _scope_too_broad(rel):
            raise ManifestError("%s: observed_scope %r is broader than lab/<task>"
                                % (task_id, rel))
        scope.append(rel)

    if mode == "dispatch":
        if not owned:
            raise ManifestError("%s: dispatch tasks need owned_files (the only "
                                "writable region)" % task_id)
        if scope:
            raise ManifestError("%s: observed_scope is a backfill concept; a "
                                "dispatch task declares owned_files" % task_id)
        effective_owned = owned
    else:
        if not workspace and not scope:
            raise ManifestError("%s: backfill tasks need a workspace (or an "
                                "explicit observed_scope)" % task_id)
        if not scope:
            scope = ["%s/**" % workspace]
        for pattern in owned:
            if _scope_too_broad(pattern):
                raise ManifestError("%s: declared owned %r is broader than "
                                    "lab/<task>; backfill observes, it never "
                                    "owns" % (task_id, pattern))
        effective_owned = []       # a historical task never gains write rights

    deps = [str(item) for item in (raw.get("depends_on") or [])]
    external = []
    for item in raw.get("external_dependencies") or []:
        ref = str(item.get("ref") or "").strip()
        state = str(item.get("state") or "OPEN").upper()
        if not ref:
            raise ManifestError("%s: external dependency without ref" % task_id)
        if state not in EXTERNAL_STATES:
            raise ManifestError("%s: bad external state %r for %s"
                                % (task_id, state, ref))
        external.append({"ref": ref, "state": state,
                         "evidence": util.norm_rel(item.get("evidence") or ""),
                         "note": str(item.get("note") or "")})

    inputs = []
    for item in raw.get("inputs") or []:
        path = util.assert_safe_rel(item.get("path") or "",
                                    where="%s inputs" % task_id)
        inputs.append({"path": path,
                       "root": str(item.get("root") or "release"),
                       "role": str(item.get("role") or "参考")})

    baseline = raw.get("baseline") or {}
    baseline_paths = [util.assert_safe_rel(p, where="%s baseline" % task_id)
                      for p in (baseline.get("paths") or [])]
    if not baseline_paths:
        raise ManifestError("%s: baseline.paths is empty" % task_id)
    if mode == "backfill" and str(baseline.get("root") or "release") == "release":
        raise ManifestError("%s: a backfill baseline is the delivery/evidence set "
                            "in the project, not the release tree" % task_id)

    delivery = [str(item) for item in (raw.get("delivery") or [])]
    acceptance = [str(item) for item in (raw.get("acceptance") or [])]
    if not acceptance:
        raise ManifestError("%s: acceptance is empty" % task_id)

    return {
        "task_id": task_id,
        "source_task_id": str(raw.get("source_task_id") or ""),
        "title": str(raw.get("title") or task_id),
        "goal": str(raw.get("goal") or "").strip(),
        "template": template,
        "mode": mode,
        "kind": str(raw.get("kind") or "build"),
        "risk": risk,
        "priority": priority,
        "executor": str(raw.get("executor") or "未指定（人工选择）"),
        "workspace": workspace,
        "owned_files": effective_owned,
        "declared_owned": list(owned),
        "observed_scope": scope,
        "depends_on": deps,
        "external_dependencies": external,
        "inputs": inputs,
        "baseline": {
            "root": str(baseline.get("root") or "release"),
            "paths": baseline_paths,
            "declared_digest": str(baseline.get("declared_digest") or ""),
            "label": str(baseline.get("label") or ""),
        },
        "snapshot": _snapshot(raw.get("snapshot"), task_id),
        "adapt": _adapt(raw.get("adapt"), task_id),
        "constraints": [str(item) for item in (raw.get("constraints") or [])],
        "acceptance": acceptance,
        "delivery": delivery or ["RESULT.json", "REPORT.md", "证据文件（带 sha256）"],
        "interface": {"provides": list((raw.get("interface") or {}).get("provides") or []),
                      "consumes": list((raw.get("interface") or {}).get("consumes") or [])},
        "known_limitations": [str(item) for item in (raw.get("known_limitations") or [])],
        "notes": str(raw.get("notes") or ""),
    }


def load(path, *, release_root=None, project_root=None) -> dict:
    doc = util.read_json(path)
    if not isinstance(doc, dict):
        raise ManifestError("manifest is not a JSON object: %s" % path)
    if doc.get("schema") not in (None, SCHEMA_BATCH):
        raise ManifestError("manifest schema must be %s" % SCHEMA_BATCH)
    tasks = [_task(raw, doc, index) for index, raw in enumerate(doc.get("tasks") or [])]
    if not tasks:
        raise ManifestError("manifest has no tasks")
    ids = [t["task_id"] for t in tasks]
    if len(set(ids)) != len(ids):
        raise ManifestError("duplicate task_id in manifest: %s" % ids)
    for task in tasks:
        for dep in task["depends_on"]:
            if dep == task["task_id"]:
                raise ManifestError("%s depends on itself" % task["task_id"])
            if dep not in ids and not dep.startswith("EXT:"):
                raise ManifestError("%s: local depends_on %r is not in the batch; "
                                    "external dependencies belong in "
                                    "external_dependencies" % (task["task_id"], dep))

    batch = {
        "schema": SCHEMA_BATCH,
        "batch_id": str(doc.get("batch_id") or "AA04_BATCH"),
        "name": str(doc.get("name") or doc.get("batch_id") or "AA04 batch"),
        "purpose": str(doc.get("purpose") or ""),
        "project_root": str(project_root or doc.get("project_root")
                     or os.environ.get("AGENTHUB_PROJECT_ROOT") or Path.cwd()),
        "release_root": str(release_root or doc.get("release_root") or ""),
        "tasks": tasks,
        "notes": str(doc.get("notes") or ""),
        "registered_only": doc.get("registered_only") or [],
        "manifest_path": str(Path(path).resolve()),
        "manifest_sha256": util.sha256_file(path),
    }
    batch["manifest_digest"] = util.digest_of({
        "batch_id": batch["batch_id"],
        "tasks": [_task_digest_view(t) for t in tasks],
    })
    return batch


def _task_digest_view(task: dict) -> dict:
    return {key: task[key] for key in
            ("task_id", "title", "goal", "template", "mode", "kind", "risk",
             "priority", "owned_files", "observed_scope", "workspace",
             "depends_on", "external_dependencies", "inputs", "baseline",
             "snapshot", "adapt", "constraints", "acceptance", "delivery",
             "interface")}


def by_id(batch: dict, task_id: str) -> dict:
    for task in batch["tasks"]:
        if task["task_id"] == task_id:
            return task
    raise ManifestError("unknown task %r in %s" % (task_id, batch["batch_id"]))


def topological(batch: dict) -> list[str]:
    ids = [t["task_id"] for t in batch["tasks"]]
    deps = {t["task_id"]: set(t["depends_on"]) for t in batch["tasks"]}
    order, remaining = [], dict(deps)
    while remaining:
        ready = sorted(k for k, v in remaining.items() if not v)
        if not ready:
            raise ManifestError("dependency cycle: %s" % sorted(remaining))
        for key in ready:
            order.append(key)
            remaining.pop(key)
        for value in remaining.values():
            value.difference_update(ready)
    if len(order) != len(ids):
        raise ManifestError("task order lost entries")
    return order
