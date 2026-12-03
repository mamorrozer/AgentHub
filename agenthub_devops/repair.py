# -*- coding: utf-8 -*-
"""Dispatch decisions and repair drafts.

Two rules drive this module:

1. a task that already completed (or is merged) is never dispatched again;
2. only a *failed* task gets a repair draft, and the draft carries the failure
   evidence plus a minimal instruction — never a fresh module assignment.
"""
from __future__ import annotations

from pathlib import Path

from agenthub_devops import compat, conflicts, patches, schema, util


class RepairError(RuntimeError):
    pass


def _test_failure(entry: dict) -> bool:
    return (entry.get("test") or {}).get("status") == "FAIL"


def dispatch_plan(root, draft: dict) -> dict:
    rows = []
    for task in draft["tasks"]:
        entry = compat.get_entry(root, task["assignment_key"]) or {}
        live = patches.latest_for_task(root, task["task_id"])
        status = entry.get("status") or "DRAFT"
        if status == "COMPLETED" or entry.get("merged"):
            action, reason = "DONE", "已完成；不重复派发"
        elif status == "CANCELLED":
            action, reason = "SKIP_CANCELLED", "任务已取消；工作区保留审计"
        elif live and _test_failure(live):
            action, reason = "REPAIR_DRAFT", "测试失败；只生成修复草稿"
        elif live and live.get("status") in ("TESTED_PASS", "CANDIDATE", "APPROVED"):
            action, reason = "WAIT_MERGE", "候选补丁已登记；等待集成"
        elif status in ("RUNNING", "DRAFT"):
            action, reason = "DISPATCH", "尚未派发或进行中"
        else:
            action, reason = "REVIEW", "状态 %s 需人工确认" % status
        rows.append({"task_id": task["task_id"], "module_id": task["module_id"],
                     "owner": task["owner"], "status": status, "action": action,
                     "reason": reason, "patch_id": live.get("patch_id"),
                     "patch_status": live.get("status") or "NONE"})
    doc = {"schema": "s09.dispatch-plan/1", "goal_id": draft["goal_id"],
           "rows": rows, "created_at": util.now(),
           "dispatchable": [row["task_id"] for row in rows
                            if row["action"] == "DISPATCH"],
           "repairs": [row["task_id"] for row in rows
                       if row["action"] == "REPAIR_DRAFT"],
           "done": [row["task_id"] for row in rows if row["action"] == "DONE"]}
    util.write_json(Path(root) / "state" / ("dispatch_%s.json" % draft["goal_id"]), doc)
    return doc


def draft(root, draft_doc: dict, task_id: str) -> dict:
    root = Path(root).resolve()
    task = next((row for row in draft_doc["tasks"] if row["task_id"] == task_id
                 or row["module_id"] == task_id), None)
    if task is None:
        raise RepairError("unknown task %r" % task_id)
    entry = compat.get_entry(root, task["assignment_key"]) or {}
    if entry.get("merged") or entry.get("status") == "COMPLETED":
        raise RepairError("%s 已完成，不为已完成任务生成修复草稿" % task["task_id"])
    live = patches.latest_for_task(root, task["task_id"])
    if not live:
        raise RepairError("%s 没有失败补丁可供修复" % task["task_id"])
    if not _test_failure(live):
        raise RepairError("%s 的补丁没有测试失败证据；请先运行 verify-patch"
                          % task["task_id"])

    report = conflicts.summary(root, draft_doc)
    failure_rows = [row for row in report.get("conflicts") or []
                    if row.get("patch_id") == live["patch_id"]]
    test = live.get("test") or {}
    log_tail = str(test.get("log_tail") or "")
    if not log_tail and test.get("log_path"):
        log_path = root / test["log_path"]
        if log_path.is_file():
            log_tail = util.tail(log_path.read_text(encoding="utf-8", errors="replace"), 14)

    repair_id = "R_%s_%s" % (task["module_id"], util.stamp())
    next_patch = util.bump_patch_id(live["patch_id"])
    doc = {
        "schema": "s09.repair-draft/1",
        "repair_id": repair_id,
        "goal_id": draft_doc["goal_id"],
        "task_id": task["task_id"],
        "module_id": task["module_id"],
        "owner": task["owner"],
        "failed_patch": live["patch_id"],
        "base_digest": draft_doc["baseline_digest"],
        "workspace": task["workspace"],
        "next_patch_id": next_patch,
        "owned_files": task["owned_files"],
        "interfaces": task["interfaces"],
        "test_command": task["test_command"],
        "failure": {
            "status": test.get("status"),
            "exit_code": test.get("exit_code"),
            "ran": test.get("ran"), "failed": test.get("failed"),
            "log_path": test.get("log_path"),
            "log_tail": log_tail,
            "conflicts": failure_rows,
        },
        "scope": {
            "may_edit": task["owned_files"],
            "must_not": ["其他模块的 owned_files", "冻结基线之外的路径",
                         "发行目录 %s" % draft_doc["release"]["dir"],
                         "已完成的模块补丁"],
        },
        "steps": [
            "在 %s 内复现失败命令：%s" % (task["workspace"],
                                       " ".join(task["test_command"])),
            "只修失败原因，保持接口 %s 不变" % ", ".join(
                task["interfaces"]["provides"]) or "不变",
            "重新运行测试，必须全绿",
            "运行 patch-create --task %s --patch-id %s 登记修复补丁"
            % (task["task_id"], next_patch),
            "运行 verify-patch 记录结果，再交给集成者",
        ],
        "created_at": util.now(),
    }
    util.write_json(root / "repair" / ("%s.json" % repair_id), doc)
    util.write_text(root / "repair" / ("%s.md" % repair_id), render_markdown(doc))
    util.write_json(root / "repair" / ("latest_%s.json" % task["task_id"]), doc)
    return doc


def render_markdown(doc: dict) -> str:
    lines = ["# 修复草稿 — %s" % doc["task_id"], "",
             "| 项 | 值 |", "| --- | --- |",
             "| 修复 ID | `%s` |" % doc["repair_id"],
             "| 失败补丁 | `%s` |" % doc["failed_patch"],
             "| 下一补丁 | `%s` |" % doc["next_patch_id"],
             "| 负责人 | `%s` |" % doc["owner"],
             "| 工作区 | `%s` |" % doc["workspace"], "",
             "## 失败证据", "",
             "```text", str(doc["failure"].get("log_tail") or "（无日志尾部）")[:600],
             "```", "",
             "## 允许修改", ""]
    lines += ["- `%s`" % item for item in doc["scope"]["may_edit"]]
    lines += ["", "## 禁止", ""]
    lines += ["- %s" % item for item in doc["scope"]["must_not"]]
    lines += ["", "## 步骤", ""]
    lines += ["%d. %s" % (index + 1, step)
              for index, step in enumerate(doc["steps"])]
    lines += ["", "> 这是修复草稿，不是新的模块任务；已完成的其他模块不会被重新派发。", ""]
    return "\n".join(lines)
