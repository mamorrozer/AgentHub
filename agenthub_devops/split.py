# -*- coding: utf-8 -*-
"""Split one development goal into independent module task drafts.

The draft is a *plan document*, not a task-state ledger.  Each task carries:

* a stable assignment key (same formula as the N04 ledger);
* one isolated workspace path and one isolation mode;
* the exact files it may write (ownership), never a blank cheque;
* dependencies and an interface contract expressed as ``src.mod:symbol``;
* a verification level derived from the requirement.
"""
from __future__ import annotations

from pathlib import Path

from agenthub_devops import compat, schema, util

SCHEMA = "s09.development-draft/1"


class SplitError(ValueError):
    pass


def split(root, goal: dict) -> dict:
    root = Path(root).resolve()
    goal = schema.validate_goal(goal)
    schema.verify_ownership_config(goal)

    source = root / goal["baseline"]["source"]
    if not source.is_dir():
        raise SplitError("baseline source not found: %s" % source)
    baseline_doc = util.baseline(source, goal["baseline"]["items"],
                                 label=goal["goal_id"])
    batch_id = goal["goal_id"]

    tasks = []
    for module in goal["modules"]:
        level = compat.verification_level(module)
        mode = schema.isolation_mode(goal, module)
        workspace = "dev_workspaces/%s" % module["task_id"]
        patch_id = "P_%s_v1" % module["module_id"]
        tasks.append({
            "schema": schema.SCHEMA_TASK,
            "batch_id": batch_id,
            "goal_id": goal["goal_id"],
            "task_id": module["task_id"],
            "module_id": module["module_id"],
            "title": module["title"],
            "goal": module["goal"],
            "kind": module["kind"],
            "stage": module["stage"],
            "owner": module["owner"],
            "risk": module["risk"],
            "owned_files": module["owned_files"],
            "depends_on": module["depends_on"],
            "interfaces": module["interfaces"],
            "definition_of_done": module["definition_of_done"],
            "known_limitations": module["known_limitations"],
            "workspace": workspace,
            "isolation": mode,
            "patch_id": patch_id,
            "test_command": goal["test"]["command"],
            "test_timeout": goal["test"]["timeout"],
            "baseline": {
                "source": goal["baseline"]["source"],
                "items": goal["baseline"]["items"],
                "digest": baseline_doc["digest"],
                "file_count": baseline_doc["file_count"],
            },
            "verification_level": level["level"],
            "independent_review_required": level["independent_review_required"],
            "verification_reasons": level["reasons"],
            "assignment_key": compat.task_key(
                baseline_doc["digest"], "s09.%s" % module["kind"],
                module["goal"], module["owned_files"]),
            "status": "DRAFT",
        })

    doc = {
        "schema": SCHEMA,
        "goal_id": goal["goal_id"],
        "title": goal["title"],
        "summary": goal["summary"],
        "source": goal["baseline"]["source"],
        "baseline_items": goal["baseline"]["items"],
        "baseline_digest": baseline_doc["digest"],
        "baseline_file_count": baseline_doc["file_count"],
        "baseline_files": baseline_doc["files"],
        "isolation": goal["isolation"],
        "release": goal["release"],
        "test": goal["test"],
        "order": goal["order"],
        "tasks": tasks,
        "created_at": util.now(),
    }

    for task in tasks:
        brief = schema.render_task_brief(
            goal, module_by(goal, task["module_id"]),
            workspace=task["workspace"],
            baseline_digest=doc["baseline_digest"], patch_id=task["patch_id"])
        util.write_text(root / "task_briefs" / ("%s.md" % task["task_id"]), brief)

    util.write_text(root / "drafts" / ("%s.contract.md" % batch_id),
                    schema.render_contract_markdown(goal))
    util.write_json(root / "drafts" / ("%s.json" % batch_id), doc)
    util.write_text(root / "drafts" / ("%s.md" % batch_id), render_markdown(doc))
    return doc


def module_by(goal: dict, module_id: str) -> dict:
    for row in goal["modules"]:
        if row["module_id"] == module_id:
            return row
    raise SplitError("unknown module %r" % module_id)


def load(root, goal_id: str) -> dict:
    path = Path(root) / "drafts" / ("%s.json" % goal_id)
    if not path.is_file():
        raise SplitError("draft not found: %s" % path)
    return util.read_json(path, {})


def task_by_id(draft: dict, task_id: str) -> dict:
    for row in draft.get("tasks") or []:
        if row["task_id"] == task_id or row["module_id"] == task_id:
            return row
    raise SplitError("unknown task %r in draft %s"
                     % (task_id, draft.get("goal_id")))


def render_markdown(doc: dict) -> str:
    lines = [
        "# 任务拆分 — %s" % doc["goal_id"], "",
        "目标: %s" % doc["title"], "",
        "基线: `%s`，文件 %d，摘要 `%s`" % (
            doc["source"], doc["baseline_file_count"],
            util.short(doc["baseline_digest"], 16)),
        "",
        "| 任务 | 模块 | 负责人 | 隔离 | 拥有文件 | 依赖 | 接口(提供/依赖) | 等级 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for task in doc["tasks"]:
        lines.append("| %s | %s | %s | %s | %s | %s | %s / %s | %s |" % (
            task["task_id"], task["module_id"], task["owner"], task["isolation"],
            "<br>".join("`%s`" % item for item in task["owned_files"]),
            ", ".join(task["depends_on"]) or "—",
            ", ".join("`%s`" % item for item in task["interfaces"]["provides"]) or "—",
            ", ".join("`%s`" % item for item in task["interfaces"]["consumes"]) or "—",
            task["verification_level"]))
    lines += ["", "## 拓扑顺序", "", " → ".join(doc["order"]), "",
              "## 说明", "",
              "- 每个任务只有一个工作区，工作区从同一冻结基线创建。",
              "- 已完成的 assignment key 不会被再次派发；失败任务只生成修复草稿。",
              "- 候选补丁必须带 `base_digest`，基线漂移会在集成前被拒绝。", ""]
    return "\n".join(lines)
