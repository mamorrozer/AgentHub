# -*- coding: utf-8 -*-
"""Aggregate many task RESULT.json files into one ChatGPT-readable report."""
from __future__ import annotations

import json
from pathlib import Path

from n04_workflows import batch, hashing, runtime

SCHEMA = "n04.project-report/1"


def _load_result(task: dict, root: Path) -> dict:
    ws = root / "tasks" / task["task_id"]
    doc = hashing.read_json(ws / "RESULT.json", {})
    if not doc:
        doc = {"schema": "n04.result/1", "task_id": task["task_id"],
               "status": "NOT_RUN", "template": task["template"],
               "verification_level": task.get("verification_level"),
               "steps": [], "artifacts": [], "known_limitations": []}
    return doc


def collect(root, batch_ids: list[str]) -> dict:
    root = Path(root).resolve()
    tasks = []
    batches = []
    for batch_id in batch_ids:
        draft_doc = batch.load(root, batch_id)
        batches.append({"batch_id": batch_id, "source_digest": draft_doc.get("source_digest"),
                        "name": draft_doc.get("name"), "order": draft_doc.get("order")})
        for task_id in draft_doc.get("order") or []:
            task = batch.task_by_id(draft_doc, task_id)
            result = _load_result(task, root)
            tasks.append({"task": task, "result": result,
                          "batch_id": batch_id})
    return {
        "schema": SCHEMA,
        "generated_at": hashing.now(),
        "runtime": runtime.facts() if _runtime_ready() else {"tree": "unknown"},
        "batches": batches,
        "tasks": tasks,
    }


def _runtime_ready() -> bool:
    try:
        runtime.bootstrap()
        return True
    except Exception:  # noqa: BLE001
        return False


def _short(value, size=12):
    return str(value or "")[:size]


def render_markdown(doc: dict) -> str:
    tasks = doc.get("tasks") or []
    lines = [
        "# AgentHub N04 — 工程协作工作流项目报告",
        "",
        "生成时间: %s  " % doc.get("generated_at"),
        "运行时: `%s`  " % (doc.get("runtime") or {}).get("python"),
        "安装树: `%s`  " % (doc.get("runtime") or {}).get("tree"),
        "批次: %s" % ", ".join("`%s`" % b["batch_id"] for b in doc.get("batches") or []),
        "",
        "本报告可由 ChatGPT 直接读取；每个任务的完整证据在各自工作区的 "
        "`RESULT.json`，不需要把源码复制进聊天。",
        "",
        "## 总览",
        "",
        "| 任务 | 模板 | 状态 | 等级 | 路由 | Run ID | 基线 | 交付 | 复用 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in tasks:
        task = row["task"]
        result = row["result"]
        lines.append("| %s | %s | **%s** | %s | %s | `%s` | `%s` | `%s` | %s |" % (
            task["task_id"], task["template"], result.get("status"),
            result.get("verification_level") or task.get("verification_level"),
            result.get("route") or "-", result.get("run_id") or "-",
            _short((result.get("baseline") or {}).get("source_digest")),
            _short((result.get("delivery") or {}).get("digest")),
            "是" if result.get("reused") else "否"))
    lines += ["", "## 依赖与交接", "",
              "```text"]
    lines += _dependency_lines(tasks)
    lines += ["```", "",
              "## 任务明细", ""]
    for row in tasks:
        task = row["task"]
        result = row["result"]
        lines += ["### %s — %s" % (task["task_id"], task["template"]), "",
                  "- 目标: %s" % (task.get("goal") or result.get("goal") or ""),
                  "- 状态: **%s**；等级 `%s`；独立审查: %s" % (
                      result.get("status"),
                      result.get("verification_level") or task.get("verification_level"),
                      "需要" if result.get("independent_review_required") else "不需要"),
                  "- 工作区: `%s`" % (result.get("delivery_paths") or {}).get("workspace"),
                  "- RESULT: `%s`" % (result.get("delivery_paths") or {}).get("result")]
        modified = result.get("modified_files") or []
        lines.append("- 修改文件: %d" % len(modified))
        for item in modified[:8]:
            lines.append("  - `%s` sha256=%s" % (item["path"],
                                                _short(item.get("sha256"), 16)))
        if len(modified) > 8:
            lines.append("  - ... 其余见 RESULT.json")
        tests = result.get("tests") or {}
        if tests:
            lines.append("- 测试: 执行 %s，通过 %s，失败 %s，退出码 %s" % (
                tests.get("ran"), tests.get("passed"), tests.get("failed"),
                tests.get("exit_code")))
        review = result.get("review") or {}
        if review.get("status") and review["status"] != "NOT_REQUIRED":
            lines.append("- 审查: `%s` / `%s`" % (review.get("status"),
                                                  review.get("conclusion") or
                                                  review.get("verified")))
        limits = result.get("known_limitations") or []
        for item in limits[:3]:
            lines.append("- 限制: %s" % item)
        lines.append("")
    lines += ["## 产物哈希索引", "",
              "| 任务 | 产物 | SHA256 | 存在 |",
              "| --- | --- | --- | --- |"]
    seen = set()
    for row in tasks:
        task = row["task"]
        for artifact in row["result"].get("artifacts") or []:
            rel = artifact.get("path")
            if not rel or (task["task_id"], rel) in seen:
                continue
            seen.add((task["task_id"], rel))
            lines.append("| %s | `%s` | `%s` | %s |" % (
                task["task_id"], rel, _short(artifact.get("sha256"), 24),
                "是" if artifact.get("exists") else "否"))
    lines += ["", "## 复现", "",
              "```powershell",
              "python -m n04_workflows.cli draft --manifest batches\\demo_batch.json",
              "python -m n04_workflows.cli run --batch B_DEMO",
              "python -m n04_workflows.cli aggregate --batches B_DEMO B_FAULT",
              "```", "",
              "## 边界", "",
              "- 所有 Worker 均为虚拟假 Worker；Local 步骤是真实子进程。",
              "- 未发起真实在线模型请求，未 push GitHub，未修改 ACL/全局配置。",
              "- 每个任务独立工作区；上游只通过冻结基线与哈希交接。", ""]
    return "\n".join(lines)


def _dependency_lines(tasks: list[dict]) -> list[str]:
    lines = []
    for row in tasks:
        task = row["task"]
        deps = task.get("depends_on") or []
        if deps:
            lines.append("%s <- %s" % (task["task_id"], ", ".join(deps)))
        else:
            lines.append("%s <- (frozen source)" % task["task_id"])
    return lines


def write(root, doc: dict, name: str = "PROJECT_REPORT") -> dict:
    root = Path(root).resolve()
    index = {
        "schema": "n04.project-index/1",
        "generated_at": doc.get("generated_at"),
        "batches": doc.get("batches"),
        "tasks": [{
            "task_id": row["task"]["task_id"],
            "batch_id": row["batch_id"],
            "template": row["task"]["template"],
            "status": row["result"].get("status"),
            "verification_level": row["result"].get("verification_level"),
            "run_id": row["result"].get("run_id"),
            "depends_on": row["task"].get("depends_on"),
            "result_path": (row["result"].get("delivery_paths") or {}).get("result"),
            "workspace": (row["result"].get("delivery_paths") or {}).get("workspace"),
        } for row in doc.get("tasks") or []],
        "artifacts": [{"task_id": row["task"]["task_id"],
                       "path": artifact.get("path"),
                       "sha256": artifact.get("sha256")}
                      for row in doc.get("tasks") or []
                      for artifact in row["result"].get("artifacts") or []],
    }
    hashing.write_json(root / ("%s.json" % name), index)
    markdown = render_markdown(doc)
    (root / ("%s.md" % name)).write_text(markdown, encoding="utf-8", newline="\n")
    return {"report": str(root / ("%s.md" % name)),
            "index": str(root / ("%s.json" % name)),
            "chars": len(markdown), "tasks": len(doc.get("tasks") or [])}
