# -*- coding: utf-8 -*-
"""A complete handoff text for the next AI conversation.

The point is that a fresh assistant can pick the work up without reading this
conversation: it gets the machine shape, the state of every task, the exact
commands that are allowed, and the list of things it must not do.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from . import paths

SCHEMA = "agenthub.taskcenter.handoff/1"


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _task_block(task: dict) -> list:
    runtime = task.get("runtime") or {}
    approval = task.get("approval") or {}
    dag = task.get("dag") or {}
    lines = [
        "### %s — %s" % (task["task_id"], task["state_label"]),
        "",
        "- 来源：`%s`（%s）" % (task["source"], task["source_label"]),
        "- 工程 / 模板 / 模式：`%s` / `%s` / `%s`"
        % (task["project_id"], task["template"], task["mode"]),
        "- 优先级 / 依赖 / Worker 偏好：%s / %s / `%s`"
        % (task.get("priority"), ", ".join(task.get("depends_on") or []) or "无",
           task.get("worker_pref")),
        "- 目标：%s" % (task.get("goal") or "—"),
        "- 约束：%s" % "；".join(str(x) for x in task.get("constraints") or []) if task.get("constraints")
        else "- 约束：—",
        "- DAG：%d/%d（%s）" % (dag.get("done", 0), dag.get("total", 0), dag.get("source")),
        "- 客户端/模型：%s；模型调用 %s"
        % (", ".join("%s·%s" % (c.get("client"), c.get("model")) for c in runtime.get("clients") or []),
           runtime.get("model_calls") if runtime.get("model_calls") is not None else 0),
        "- 工作区：`%s`" % (runtime.get("workspace") or "—"),
        "- 预算：%s" % json.dumps(runtime.get("budget") or {}, ensure_ascii=False,
                                  sort_keys=True),
        "- 审批状态：%s（摘要 `%s`）" % (approval.get("state") or "—",
                                    (approval.get("digest") or "")[:12] or "—"),
    ]
    if approval.get("command"):
        lines.append("- 本地审批命令（必须由人执行）：`%s`" % approval["command"])
    failure = task.get("failure")
    if failure:
        lines += ["- 失败原因：`%s` %s" % (failure.get("code"), failure.get("summary") or ""),
                  "- 建议：%s" % (failure.get("suggestion") or "—")]
    if task.get("artifacts"):
        lines.append("- 产物：%s" % ", ".join(
            "%s(%s)" % (a.get("name"), (a.get("sha256") or "")[:10])
            for a in task["artifacts"][:8]))
    lines.append("")
    return lines


def build(config, collection: dict, *, task_id: str = "", source: str = "") -> dict:
    runtime = collection.get("runtime") or {}
    tasks = collection.get("tasks") or []
    if task_id:
        wanted = [t for t in tasks if t["task_id"] == task_id
                  and (not source or t["source"] == source)]
        title = "## 单任务交接：%s" % task_id
    else:
        wanted = tasks
        title = "## 全盘交接"
    counts = collection.get("counts") or {}
    lines = [
        "# AgentHub 任务中心 · 交接文本",
        "",
        "生成时间：%s" % _iso(),
        "",
        "## 你在接手什么",
        "",
        "AgentHub 是 Windows 本地多 AI 协作平台（v0.3.0-dev：Controller + Worker + N02 远程任务桥 "
        "+ N04 工程工作流 + N05 成本控制 + 八页控制台）。任务中心（S02）负责**统一只读展示**"
        "远程草稿、待审批、运行中、已完成、失败与 UNCERTAIN，并**生成**四类任务草稿；"
        "它不批准、不执行、不授予预算。",
        "",
        "## 机器事实",
        "",
        "- 运行版本：%s / %s（%s）" % (runtime.get("baseline_id") or "—",
                                  runtime.get("build_id") or "—",
                                  runtime.get("channel") or "—"),
        "- 控制器树：`%s`" % ((config.sources[0].controller_tree if config.sources else "") or "—"),
        "- 任务中心工作目录：`%s`" % paths.as_posix(config.home),
    ]
    for item in collection.get("sources") or []:
        lines.append("- 来源 `%s`：%s（账本 `%s`，打开方式 %s）"
                     % (item.get("id"), item.get("label"),
                        paths.as_posix(config.source(item.get("id")).ledger
                                       if config.source(item.get("id")) else ""),
                        item.get("open_mode") or "—"))
    lines += ["", "## 状态快照", "",
              "| 分组 | 数量 |", "| --- | ---: |"]
    for key, label in (collection.get("group_labels") or {}).items():
        lines.append("| %s | %d |" % (label, counts.get(key, 0)))
    lines += ["", title, ""]
    if not wanted:
        lines.append("没有匹配的任务。")
    for task in wanted:
        lines += _task_block(task)
    lines += [
        "## 允许的下一步（只能由本地控制台执行）",
        "",
        "```bat",
        "cd /d %s" % ("<N02 工作区>"),
        "agenthub-admin.cmd task-scan                 REM 校验收件箱并登记（会写账本）",
        "agenthub-admin.cmd task-approve <task_id>    REM 仅本地 TTY；要求逐字输入 APPROVE 短语",
        "agenthub-admin.cmd task-run <task_id>        REM 已批准才执行，一次，不重放",
        "agenthub-admin.cmd task-result <task_id>     REM 分页读结果",
        "agenthub-admin.cmd task-export <task_id>     REM 用账本交叉复核全部哈希",
        "agenthub-admin.cmd task-repair <task_id> --step <step> --policy retry   REM 仅 FAILED",
        "agenthub-admin.cmd task-reconcile <task_id>  REM 仅 RUNNING 孤儿，关闭为 UNCERTAIN",
        "```",
        "",
        "## 硬约束（不要尝试绕过）",
        "",
        "- 网页/任务中心不得审批、不得执行、不得授予预算或冒充用户确认；只展示摘要并复制命令。",
        "- UNCERTAIN 永不自动重放；重试必须换新 `task_id` 并重新审批。",
        "- 不启动真实在线 Worker、不创建 VM、不 push GitHub、不新增生产任务数据库。",
        "- 不修改其他任务工作区、正式发行目录、全局配置或系统权限。",
        "- 取消只是**请求文件**；真正关闭状态由本地 CLI 完成。",
        "",
        "## 当前最需要人决定的事",
        "",
    ]
    pending = [t for t in wanted if t["state_group"] in ("pending", "remote_draft")]
    failed = [t for t in wanted if t["state_group"] in ("failed", "uncertain")]
    if pending:
        for task in pending:
            lines.append("- `%s`：先登记再审批（%s）" % (task["task_id"],
                                                   (task.get("approval") or {}).get("command")
                                                   or "task-scan"))
    if failed:
        for task in failed:
            lines.append("- `%s`：%s" % (task["task_id"],
                                       ((task.get("failure") or {}).get("suggestion")
                                        or "查看失败步骤后决定是否本地修复")))
    if not pending and not failed:
        lines.append("- 没有待审批或失败的任务。")
    text = "\n".join(lines) + "\n"
    return {"schema": SCHEMA, "generated_at": _iso(),
            "task_id": task_id or "", "format": "md", "text": text,
            "task_count": len(wanted)}


def write(config, collection: dict, *, task_id: str = "", source: str = "") -> dict:
    if task_id and not __import__("re").fullmatch(r"N02-[A-Z0-9][A-Z0-9-]{3,40}", task_id):
        raise ValueError("invalid task_id")
    doc = build(config, collection, task_id=task_id, source=source)
    paths.ensure_dir(config.reports_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    name = ("handoff-%s-%s.md" % (task_id, stamp)) if task_id else ("handoff-all-%s.md" % stamp)
    target = config.reports_dir / name
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(doc["text"])
    doc["path"] = paths.as_posix(target)
    doc["bytes"] = target.stat().st_size
    return doc
