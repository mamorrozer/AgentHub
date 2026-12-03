# -*- coding: utf-8 -*-
"""Detect conflicts *before* anything is merged.

Six independent checks, each with a stable kind so a report can be diffed:

``PATCH_HASH_MISMATCH``        the diff on disk no longer matches its record;
``WORKSPACE_DRIFT``            the workspace moved on after registration (warning);
``BASELINE_DRIFT``             the patch was built from another baseline;
``STALE_BASE``                 the target file / before-image changed underneath;
``FILE_OVERLAP``               two candidates edit the same file;
``OWNERSHIP_VIOLATION``        a patch touches a file its module does not own;
``INTERFACE_DUPLICATE_PROVIDER`` two modules claim the same provided symbol;
``DEPENDENCY_UNSATISFIED``     a dependency has no candidate patch;
``TEST_FAILED``                the module's own test run is red.
"""
from __future__ import annotations

from pathlib import Path

from agenthub_devops import interfaces, isolation, patches, schema, util

SCHEMA = "s09.conflict-report/1"


def _add(rows: list, kind: str, severity: str, detail: str, **extra) -> None:
    rows.append({"kind": kind, "severity": severity, "detail": detail, **extra})


def analyse(root, draft: dict, *, write: bool = True) -> dict:
    root = Path(root).resolve()
    rows = []
    candidates = patches.live(root)
    baseline = {row["path"]: row["sha256"] for row in draft["baseline_files"]}
    tasks = {task["task_id"]: task for task in draft["tasks"]}

    by_task = {}
    for entry in candidates:
        by_task.setdefault(entry["task_id"], []).append(entry)
        if entry.get("base_digest") != draft["baseline_digest"]:
            _add(rows, "BASELINE_DRIFT", "error",
                 "patch %s built on %s, frozen baseline is %s" % (
                     entry["patch_id"], util.short(entry.get("base_digest"), 12),
                     util.short(draft["baseline_digest"], 12)),
                 patch_id=entry["patch_id"], task_id=entry["task_id"])
        probe = patches.verify(root, entry["patch_id"])
        failed = [row for row in probe.get("checks") or [] if not row["ok"]]
        diff_bad = [row for row in failed if row.get("check") == "diff_sha256"]
        file_bad = [row for row in failed if row.get("check") != "diff_sha256"]
        if diff_bad:
            _add(rows, "PATCH_HASH_MISMATCH", "error",
                 "patch %s failed hash verification" % entry["patch_id"],
                 patch_id=entry["patch_id"], task_id=entry["task_id"],
                 checks=diff_bad)
        if file_bad:
            # the diff is intact; the workspace simply moved on after
            # registration (a probe, a later edit, a test artifact).
            _add(rows, "WORKSPACE_DRIFT", "warning",
                 "workspace of %s no longer matches the registered after-image"
                 % entry["patch_id"],
                 patch_id=entry["patch_id"], task_id=entry["task_id"],
                 checks=file_bad)
        task = tasks.get(entry["task_id"]) or {}
        for row in entry.get("files") or []:
            if not schema.owns(task, row["path"]):
                _add(rows, "OWNERSHIP_VIOLATION", "error",
                     "patch %s touches unowned file %s" % (entry["patch_id"], row["path"]),
                     patch_id=entry["patch_id"], task_id=entry["task_id"],
                     path=row["path"])
            base_sha = baseline.get(row["path"], "")
            if row["status"] == "added":
                if base_sha:
                    _add(rows, "STALE_BASE", "error",
                         "%s already exists in the baseline" % row["path"],
                         patch_id=entry["patch_id"], task_id=entry["task_id"],
                         path=row["path"])
            elif base_sha != row.get("before_sha256"):
                _add(rows, "STALE_BASE", "error",
                     "%s before-image does not match the frozen baseline" % row["path"],
                     patch_id=entry["patch_id"], task_id=entry["task_id"],
                     path=row["path"])
        test = entry.get("test") or {}
        if test.get("status") == "FAIL":
            _add(rows, "TEST_FAILED", "error",
                 "patch %s failed its module test run" % entry["patch_id"],
                 patch_id=entry["patch_id"], task_id=entry["task_id"],
                 log=test.get("log_path"))

    for task_id, entries in sorted(by_task.items()):
        if len(entries) > 1:
            _add(rows, "DUPLICATE_CANDIDATE", "warning",
                 "%s has %d live candidates: %s" % (
                     task_id, len(entries),
                     ", ".join(row["patch_id"] for row in entries)),
                 task_id=task_id,
                 patch_ids=[row["patch_id"] for row in entries])

    owners = {}
    for entry in candidates:
        for row in entry.get("files") or []:
            owners.setdefault(row["path"], []).append(entry)
    for path, entries in sorted(owners.items()):
        if len(entries) > 1:
            _add(rows, "FILE_OVERLAP", "error",
                 "%s is edited by %s" % (path, ", ".join(
                     "%s(%s)" % (row["patch_id"], row["task_id"]) for row in entries)),
                 path=path,
                 patch_ids=[row["patch_id"] for row in entries],
                 task_ids=[row["task_id"] for row in entries])

    providers = {}
    for module in draft["tasks"]:
        for ref in (module.get("interfaces") or {}).get("provides") or []:
            providers.setdefault(ref, []).append(module["task_id"])
    for ref, owner_rows in sorted(providers.items()):
        if len(owner_rows) > 1:
            _add(rows, "INTERFACE_DUPLICATE_PROVIDER", "error",
                 "%s is provided by %s" % (ref, ", ".join(owner_rows)),
                 ref=ref, task_ids=owner_rows)

    for entry in candidates:
        task = tasks.get(entry["task_id"]) or {}
        for dep in task.get("depends_on") or []:
            if dep not in by_task:
                _add(rows, "DEPENDENCY_UNSATISFIED", "warning",
                     "%s depends on %s which has no live candidate"
                     % (entry["task_id"], dep),
                     task_id=entry["task_id"], depends_on=dep)

    errors = [row for row in rows if row["severity"] == "error"]
    warnings = [row for row in rows if row["severity"] == "warning"]
    doc = {
        "schema": SCHEMA,
        "goal_id": draft["goal_id"],
        "baseline_digest": draft["baseline_digest"],
        "candidates": [row["patch_id"] for row in candidates],
        "conflicts": rows,
        "errors": len(errors),
        "warnings": len(warnings),
        "blocked_patches": sorted({row["patch_id"] for row in errors
                                   if row.get("patch_id")}),
        "blocked_paths": sorted({row["path"] for row in errors if row.get("path")}),
        "ok": not errors,
        "checked_at": util.now(),
    }
    if write:
        util.write_json(root / "checks" / ("%s.conflicts.json" % draft["goal_id"]), doc)
        util.write_text(root / "checks" / ("%s.conflicts.md" % draft["goal_id"]),
                        render_markdown(doc))
    return doc


def render_markdown(doc: dict) -> str:
    lines = ["# 补丁冲突检查 — %s" % doc["goal_id"], "",
             "候选补丁: %d · 错误: %d · 警告: %d" % (
                 len(doc["candidates"]), doc["errors"], doc["warnings"]), ""]
    if not doc["conflicts"]:
        lines += ["无冲突。", ""]
        return "\n".join(lines)
    lines += ["| 级别 | 类型 | 对象 | 说明 |", "| --- | --- | --- | --- |"]
    for row in doc["conflicts"]:
        target = row.get("patch_id") or row.get("ref") or row.get("path") or \
            row.get("task_id") or "—"
        lines.append("| %s | `%s` | `%s` | %s |" % (
            row["severity"], row["kind"], target, row["detail"]))
    lines += ["", "## 处理原则", "",
              "- 文件重叠与基线漂移属于硬冲突：不进入自动合并，由集成者要求重排或重做。",
              "- 接口重复提供必须二选一，不能同时合并。",
              "- 测试失败的补丁只生成修复草稿，不重复派发已完成任务。", ""]
    return "\n".join(lines)


def summary(root, draft: dict) -> dict:
    path = Path(root) / "checks" / ("%s.conflicts.json" % draft["goal_id"])
    return util.read_json(path, {})
