# -*- coding: utf-8 -*-
"""RESULT.json and the short per-task delivery report.

RESULT.json is intentionally small enough for ChatGPT (via Remote Desktop
Commander) to read directly: task id, baseline, status, changed files, test
result, review, known limits and delivery paths.  Hashes are recomputed from
disk at write time, never trusted from a label.
"""
from __future__ import annotations

import json
from pathlib import Path

from n04_workflows import hashing, workspace as workspace_mod

SCHEMA = "n04.result/1"

LAB_LIMITS = [
    "本轮只使用 Local 与虚拟假 Worker，没有真实模型在线调用。",
    "虚拟 Worker 的产物是确定性载荷，不代表真实模型质量。",
    "RESULT.json 的哈希在写盘时从磁盘重算，不信任步骤标签。",
]


def _state(workspace: Path) -> dict:
    return hashing.read_json(workspace / ".agenthub_personal" / "state.json", {})


def _hash_if_exists(workspace: Path, rel: str) -> str:
    path = workspace / rel
    return hashing.sha256_file(path) if path.is_file() else ""


def collect(workspace, task: dict, baseline: dict, run_info: dict) -> dict:
    workspace = Path(workspace).resolve()
    task = dict(task)
    state = _state(workspace)
    steps = []
    artifact_rows = {}
    for step in state.get("steps") or []:
        rows = []
        for artifact in step.get("artifacts") or []:
            rel = str(artifact.get("path") or "")
            if not rel:
                continue
            row = {"path": rel, "sha256": _hash_if_exists(workspace, rel),
                   "exists": (workspace / rel).is_file()}
            rows.append(row)
            artifact_rows.setdefault(rel, row)
        steps.append({
            "step_id": step.get("step_id"),
            "role": step.get("role"),
            "agent": step.get("agent"),
            "status": step.get("status"),
            "attempt": step.get("attempt"),
            "run_id": step.get("run_id"),
            "reason_code": step.get("reason_code"),
            "artifacts": rows,
        })
    tests = hashing.read_json(workspace / "results" / "test_outcome.json", {}) or None
    review = state.get("review") or {}
    verified = hashing.read_json(workspace / "results" / "review_verified.json", {}) or None
    l04 = run_info.get("l04_report") or {}
    status = str(l04.get("status") or run_info.get("status") or "UNKNOWN")
    if status in ("REUSE_TERMINAL",):
        status = "COMPLETED"
    delivery = workspace_mod.delivery_digest(workspace)
    modified = workspace_mod.modified_files(workspace, baseline)
    limitations = list(task.get("known_limitations") or [])
    limitations += LAB_LIMITS
    if task.get("verification_level") == "L2":
        limitations.append("L2 独立审查只验证身份与哈希绑定，不替代真实内容评审。")

    result = {
        "schema": SCHEMA,
        "task_id": task.get("task_id"),
        "batch_id": task.get("batch_id"),
        "requirement_id": task.get("requirement_id"),
        "template": task.get("template"),
        "goal": task.get("goal"),
        "engineering_id": task.get("engineering_id"),
        "n02_task_id": task.get("n02_task_id"),
        "task_key": task.get("task_key") or task.get("identity_key"),
        "input_digest": task.get("input_digest") or baseline.get("digest"),
        "policy_digest": task.get("policy_digest"),
        "status": status,
        "verification_level": task.get("verification_level"),
        "independent_review_required": task.get("independent_review_required"),
        "run_id": run_info.get("run_id"),
        "reused": bool(run_info.get("reused")),
        "baseline": {
            "source": baseline.get("source"),
            "source_digest": baseline.get("digest"),
            "file_count": baseline.get("file_count"),
            "depends_on": list(task.get("depends_on") or []),
        },
        "delivery": {
            "digest": delivery["digest"],
            "file_count": delivery["file_count"],
            "path": str(workspace),
        },
        "route": (l04.get("plan") or {}).get("route"),
        "model_calls": (l04.get("plan") or {}).get("model_calls"),
        "steps": steps,
        "modified_files": modified,
        "artifacts": sorted(artifact_rows.values(), key=lambda r: r["path"]),
        "tests": tests,
        "review": {
            "status": review.get("status"),
            "conclusion": review.get("independent_conclusion"),
            "evidence": review.get("evidence"),
            "verified": verified.get("conclusion") if verified else None,
            "identity": verified.get("identity") if verified else None,
        },
        "ownership": run_info.get("ownership"),
        "known_limitations": limitations,
        "delivery_paths": {
            "workspace": str(workspace),
            "result": str(workspace / "RESULT.json"),
            "report": str(workspace / "REPORT.md"),
            "workflow": str(workspace / "workflow.json"),
            "handoff": str(workspace / "inputs" / "handoff.json"),
            "l04_report": str(workspace / "results" / "l04_run_report.json"),
        },
        "completed_at": hashing.now(),
    }
    return result


def render_report(result: dict) -> str:
    lines = [
        "# RESULT — %s" % result.get("task_id"),
        "",
        "| 项 | 值 |",
        "| --- | --- |",
        "| 状态 | **%s** |" % result.get("status"),
        "| 模板 | `%s` |" % result.get("template"),
        "| 验证等级 | `%s` |" % result.get("verification_level"),
        "| 路由 | `%s` |" % result.get("route"),
        "| Run ID | `%s` |" % result.get("run_id"),
        "| 基线摘要 | `%s` |" % str((result.get("baseline") or {}).get("source_digest") or "")[:16],
        "| 交付摘要 | `%s` |" % str((result.get("delivery") or {}).get("digest") or "")[:16],
        "| 复用 | %s |" % ("是" if result.get("reused") else "否"),
        "",
        "## 步骤",
        "",
        "| 步骤 | 角色 | 执行者 | 状态 | 尝试 | 产物 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for step in result.get("steps") or []:
        lines.append("| %s | %s | %s | %s | %s | %s |" % (
            step.get("step_id"), step.get("role"), step.get("agent"),
            step.get("status"), step.get("attempt"),
            len(step.get("artifacts") or [])))
    lines += ["", "## 修改文件", ""]
    if result.get("modified_files"):
        for row in result["modified_files"]:
            lines.append("- `%s` sha256=%s" % (row["path"],
                                               str(row.get("sha256") or "")[:16]))
    else:
        lines.append("- 无源码修改（只读任务）")
    tests = result.get("tests") or {}
    lines += ["", "## 测试", ""]
    if tests:
        lines.append("- 退出码 %s，执行 %s，通过 %s，失败 %s" % (
            tests.get("exit_code"), tests.get("ran"), tests.get("passed"),
            tests.get("failed")))
        lines.append("- 日志 `%s` sha256=%s" % (
            tests.get("log_path"), str(tests.get("log_sha256") or "")[:16]))
    else:
        lines.append("- 本任务无 Local 测试步骤")
    lines += ["", "## 审查", ""]
    review = result.get("review") or {}
    lines.append("- 状态: `%s`，独立结论: `%s`" % (
        review.get("status"), review.get("conclusion") or review.get("verified")))
    if review.get("identity"):
        checks = review["identity"].get("checks") or {}
        lines.append("- 身份/运行/跨厂商/哈希/归属: %s" % (
            " / ".join("%s=%s" % (key, value) for key, value in checks.items())))
    lines += ["", "## 已知限制", ""]
    lines += ["- %s" % item for item in result.get("known_limitations") or []]
    paths = result.get("delivery_paths") or {}
    lines += ["", "## 交付路径", "",
              "- RESULT: `%s`" % paths.get("result"),
              "- 报告: `%s`" % paths.get("report"),
              "- 工作区: `%s`" % paths.get("workspace"),
              "- L04 报告: `%s`" % paths.get("l04_report"),
              ""]
    return "\n".join(lines)


def write(workspace, result: dict) -> dict:
    workspace = Path(workspace)
    hashing.write_json(workspace / "RESULT.json", result)
    (workspace / "REPORT.md").write_text(render_report(result), encoding="utf-8",
                                         newline="\n")
    return {"result": str(workspace / "RESULT.json"),
            "report": str(workspace / "REPORT.md")}
