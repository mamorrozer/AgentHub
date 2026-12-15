# -*- coding: utf-8 -*-
"""Read-only result index for ChatGPT / Remote Desktop Commander.

The index is built only from the N02 ledger and the already-exported outbox.
It never reads task workspaces, never mutates a task and never triggers a run.
Each entry exposes exactly what a remote reader needs:

    status, template, failure reason(s), outbox artifacts, next suggestions

``task-index`` prints the same document without writing anything; every export
also refreshes ``outbox/RESULT_INDEX.json`` so the remote side has a stable,
bounded read target.
"""
from __future__ import annotations

from pathlib import Path

from n04_workflows import hashing

from . import contract

MAX_ARTIFACTS = 80


def _outbox_files(task_dir: Path, base: Path) -> list[dict]:
    rows = []
    if not task_dir.is_dir():
        return rows
    for path in sorted(task_dir.rglob("*")):
        if not path.is_file() or path.name == "SHA256SUMS.txt":
            continue
        if len(rows) >= MAX_ARTIFACTS:
            rows.append({"path": "...", "sha256": "", "bytes": 0,
                         "truncated": True})
            break
        rows.append({
            "path": path.relative_to(base).as_posix(),
            "sha256": hashing.sha256_file(path),
            "bytes": path.stat().st_size,
        })
    return rows


def _next_actions(task: dict, envelope: dict, failure: dict) -> list:
    if envelope.get("next_actions"):
        return list(envelope["next_actions"])
    state = str(task.get("state") or "")
    if state == "SUCCEEDED":
        if str(task.get("mode") or "L0") == "WORKFLOW":
            return ["只读查看 RESULT.json / PROJECT_REPORT.json"]
        return ["只读查看 N02_RESULT.json / RESULT.md"]
    if state == "FAILED":
        if failure.get("failed_steps"):
            return ["由本地控制台对失败步骤执行定向修复",
                    "修复后仍需本地确认；UNCERTAIN 不自动重放"]
        return ["查看 RESULT.md 与失败原因；不得自动重试"]
    if state == "APPROVED":
        return ["等待本地 task-run"]
    if state == "RECEIVED":
        return ["等待本地审批；远程不能审批"]
    if state == "RUNNING":
        return ["执行中；不要重复提交或自动重放"]
    if state == "INVALIDATED":
        return ["审批绑定已失效；重新提交并由本地审批"]
    if state == "REJECTED":
        return ["本地已拒绝；按原因修改后重新提交"]
    return []


def build(config, store) -> dict:
    task_rows = store.list_tasks(limit=200)
    entries = []
    for task in task_rows.get("tasks") or []:
        task_id = task["task_id"]
        out_dir = Path(config.outbox) / task_id
        envelope = hashing.read_json(out_dir / "N02_RESULT.json", {})
        n04 = hashing.read_json(out_dir / "RESULT.json", {})
        failure = envelope.get("failure") or {}
        if not failure and n04:
            failed = [{"step_id": s.get("step_id"), "status": s.get("status"),
                       "reason_code": s.get("reason_code")}
                      for s in n04.get("steps") or []
                      if s.get("status") in ("FAILED", "BLOCKED", "UNCERTAIN",
                                             "REJECTED")]
            failure = {"failed_steps": failed, "summary": ""}
        status = envelope.get("status") or task.get("result_status") or task.get("state")
        entry = {
            "task_id": task_id,
            "engineering_id": task.get("engineering_id"),
            "task_key": task.get("task_key"),
            "input_digest": task.get("input_digest"),
            "mode": task.get("mode") or "L0",
            "template": task.get("template") or "L0_deterministic",
            "state": task.get("state"),
            "status": status,
            "controller_status": envelope.get("controller_status")
            or task.get("controller_status"),
            "goal": (task.get("goal") or "")[:240],
            "received_at": task.get("received_at"),
            "finished_at": task.get("execution_finished_at"),
            "failure": failure,
            "artifacts": _outbox_files(out_dir, Path(config.outbox))
            if out_dir.is_dir() else [],
            "delivery": {
                "dir": task_id,
                "result": "RESULT.json" if (out_dir / "RESULT.json").is_file() else None,
                "project_report": "PROJECT_REPORT.json"
                if (out_dir / "PROJECT_REPORT.json").is_file() else None,
                "envelope": "N02_RESULT.json"
                if (out_dir / "N02_RESULT.json").is_file() else None,
                "human_summary": "RESULT.md"
                if (out_dir / "RESULT.md").is_file() else None,
            },
            "next_actions": _next_actions(task, envelope, failure),
        }
        entries.append(entry)
    return {
        "schema": contract.INDEX_SCHEMA,
        "generated_at": hashing.now(),
        "outbox": str(config.outbox),
        "counts": task_rows.get("counts"),
        "tasks": entries,
    }


def render_markdown(index: dict) -> str:
    lines = [
        "# AgentHub 任务结果索引",
        "",
        "生成时间: %s" % index.get("generated_at"),
        "",
        "| 任务 | 模板 | 状态 | 失败原因 | 交付 | 后续 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for item in index.get("tasks") or []:
        failure = (item.get("failure") or {}).get("summary") or "-"
        delivery = (item.get("delivery") or {}).get("result") or "-"
        lines.append("| `%s` | `%s` | **%s** | %s | `%s` | %s |" % (
            item["task_id"], item["template"], item["status"], failure,
            delivery, "; ".join(item.get("next_actions") or [])))
    lines += ["", "只读索引：不包含审批或执行入口；远程侧不能借此启动任何任务。", ""]
    return "\n".join(lines)


def write(config, store) -> dict:
    doc = build(config, store)
    target = Path(config.outbox) / "RESULT_INDEX.json"
    hashing.write_json(target, doc)
    markdown = Path(config.outbox) / "RESULT_INDEX.md"
    markdown.write_text(render_markdown(doc), encoding="utf-8", newline="\n")
    return {"path": str(target), "markdown": str(markdown),
            "tasks": len(doc.get("tasks") or []),
            "counts": doc.get("counts")}
