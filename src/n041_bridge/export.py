# -*- coding: utf-8 -*-
"""Project an N04 ``RESULT.json`` / ``PROJECT_REPORT.json`` into N02 outbox.

The outbox is the only remote-readable surface.  It gets:

    RESULT.json              verbatim N04 result (hashes already recomputed)
    PROJECT_REPORT.json      N04 project index (one task per bridge run)
    PROJECT_REPORT.md        human-readable N04 report
    workflow.json            exact template instance that ran
    RESULT.md                N02/bridge human summary
    N02_RESULT.json          unified task-bridge envelope (schema v2)
    files/<path>             bounded copies of changed source files
    evidence/                test/review/L04 evidence copies
    RESULT_INDEX.json        read-only index across all tasks

No file is trusted because a step said so: every copy is re-hashed from disk.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from n04_workflows import hashing

from . import contract, index as index_mod

MAX_FILE_BYTES = 5 * 1024 * 1024
EVIDENCE_FILES = (
    "results/test_outcome.json",
    "results/test_run.log",
    "results/review.json",
    "results/review_evidence.json",
    "results/l04_run_report.json",
    "results/FINAL_DELIVERY.md",
    "REPORT.md",
)


class ExportError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def _hash(path: Path) -> str:
    return hashing.sha256_file(path)


def _copy(src: Path, target: Path) -> dict:
    if not src.is_file():
        raise ExportError("EXPORT_SOURCE_MISSING", str(src))
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, target)
    digest = _hash(target)
    if digest != _hash(src):
        raise ExportError("EXPORT_COPY_MISMATCH", str(target))
    return {"path": target.as_posix(), "sha256": digest,
            "bytes": target.stat().st_size}


def _steps(n04_result: dict) -> list:
    out = []
    for step in n04_result.get("steps") or []:
        artifacts = step.get("artifacts") or []
        first = artifacts[0] if artifacts else {}
        out.append({
            "step_id": step.get("step_id"),
            "status": step.get("status"),
            "verdict": ("REVIEW_ACCEPTED" if step.get("role") == "review"
                        and step.get("status") == "COMPLETED" else
                        ("LOCAL_PASS" if step.get("status") == "COMPLETED" else None)),
            "review_status": (n04_result.get("review") or {}).get("status"),
            "reason_code": step.get("reason_code"),
            "attempt": step.get("attempt"),
            "run_id": step.get("run_id"),
            "artifact": Path(first.get("path") or "").name or None,
            "sha256": first.get("sha256"),
        })
    return out


def _failure(n04_result: dict) -> dict:
    failed = []
    for step in n04_result.get("steps") or []:
        if step.get("status") in ("FAILED", "BLOCKED", "UNCERTAIN", "REJECTED"):
            failed.append({"step_id": step.get("step_id"),
                           "status": step.get("status"),
                           "reason_code": step.get("reason_code"),
                           "error": step.get("error") or step.get("detail") or ""})
    return {"failed_steps": failed,
            "summary": ("; ".join("%s=%s" % (row["step_id"], row["reason_code"] or row["status"])
                                 for row in failed) or "")}


def _copy_modified(workspace: Path, out_dir: Path, n04_result: dict) -> list:
    rows = []
    for item in n04_result.get("modified_files") or []:
        rel = str(item.get("path") or "")
        if not rel or item.get("deleted"):
            continue
        source = workspace / rel
        if (Path(rel).is_absolute() or ":" in rel or ".." in Path(rel).parts
                or not source.resolve().is_relative_to(workspace.resolve())):
            raise ValueError("modified output path escapes workspace")
        if not source.is_file() or source.stat().st_size > MAX_FILE_BYTES:
            continue
        target = out_dir / "files" / rel
        copied = _copy(source, target)
        rows.append({"path": rel, "sha256": copied["sha256"],
                     "bytes": copied["bytes"],
                     "outbox_path": target.relative_to(out_dir).as_posix()})
    return rows


def _render_markdown(task: dict, n04_result: dict, envelope: dict) -> str:
    tests = n04_result.get("tests") or {}
    review = n04_result.get("review") or {}
    lines = [
        "# N02 工作流任务结果 — %s" % task["task_id"],
        "",
        "| 字段 | 值 |",
        "| --- | --- |",
        "| 任务号 | `%s` |" % task["task_id"],
        "| 工程 | `%s` |" % task.get("engineering_id"),
        "| 模板 | `%s` |" % (task.get("workflow") or {}).get("template"),
        "| 任务键 | `%s` |" % task.get("task_key"),
        "| 输入摘要 | `%s` |" % task.get("input_digest"),
        "| 状态 | **%s** |" % envelope["status"],
        "| N04 状态 | `%s` |" % envelope["controller_status"],
        "| 复用 | %s |" % ("是" if envelope["execution"].get("reused") else "否"),
        "| 运行 ID | `%s` |" % (n04_result.get("run_id") or "-"),
        "",
        "## 测试",
        "",
    ]
    if tests:
        lines.append("- 执行 %s，通过 %s，失败 %s，退出码 %s" % (
            tests.get("ran"), tests.get("passed"), tests.get("failed"),
            tests.get("exit_code")))
    else:
        lines.append("- 本任务没有 Local 测试记录")
    lines += ["", "## 审查", "",
              "- 状态: `%s`，结论: `%s`" % (
                  review.get("status"), review.get("conclusion")
                  or review.get("verified") or "-"),
              "", "## 失败步骤", ""]
    failed = envelope.get("failure", {}).get("failed_steps") or []
    if failed:
        for row in failed:
            lines.append("- `%s` %s (%s)" % (row["step_id"], row["status"],
                                             row["reason_code"] or "-"))
    else:
        lines.append("- 无")
    lines += ["", "## 产物", ""]
    for item in envelope.get("artifacts") or []:
        lines.append("- `%s` sha256=%s" % (item["name"], item["sha256"]))
    lines += ["", "## 后续建议", ""]
    for item in envelope.get("next_actions") or []:
        lines.append("- %s" % item)
    lines += ["", "## 边界", ""]
    lines += ["- %s" % item for item in envelope.get("limitations") or []]
    lines += ["", "目标: %s" % task.get("goal"), ""]
    return "\n".join(lines)


def _sums(out_dir: Path) -> Path:
    lines = []
    for path in sorted(out_dir.rglob("*")):
        if path.is_file() and path.name != "SHA256SUMS.txt":
            lines.append("%s  %s" % (_hash(path), path.relative_to(out_dir).as_posix()))
    target = out_dir / "SHA256SUMS.txt"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return target


def export(config, store, task: dict, *, n04_result: dict, workspace: Path,
           report_json: Path, report_md: Path, workflow_path: Path,
           outcome: dict) -> dict:
    task_id = task["task_id"]
    out_dir = Path(config.outbox) / task_id
    out_dir.mkdir(parents=True, exist_ok=True)
    copied = {}

    for name, source in (("RESULT.json", workspace / "RESULT.json"),
                         ("PROJECT_REPORT.json", report_json),
                         ("PROJECT_REPORT.md", report_md),
                         ("workflow.json", workflow_path)):
        target = out_dir / name
        _copy(source, target)
        copied[name] = target

    evidence = []
    for rel in EVIDENCE_FILES:
        source = workspace / rel
        if (Path(rel).is_absolute() or ":" in rel or ".." in Path(rel).parts
                or not source.resolve().is_relative_to(workspace.resolve())):
            raise ValueError("modified output path escapes workspace")
        if not source.is_file() or source.stat().st_size > MAX_FILE_BYTES:
            continue
        target = out_dir / "evidence" / rel
        copied_row = _copy(source, target)
        evidence.append({"path": rel, "sha256": copied_row["sha256"],
                         "bytes": copied_row["bytes"],
                         "outbox_path": target.relative_to(out_dir).as_posix()})

    modified = _copy_modified(workspace, out_dir, n04_result)
    template = (task.get("workflow") or {}).get("template") or n04_result.get("template")
    n04_status = str(n04_result.get("status") or outcome.get("status") or "UNKNOWN")
    succeeded = n04_status in ("COMPLETED", "REUSED", "COMPLETED_WITH_REVIEW_REQUIRED")
    failure = _failure(n04_result)

    artifacts = []
    for name in ("RESULT.json", "PROJECT_REPORT.json", "PROJECT_REPORT.md",
                 "workflow.json"):
        target = copied[name]
        artifacts.append({"step_id": "DELIVERY", "name": name,
                          "sha256": _hash(target), "size": target.stat().st_size,
                          "rel_path": target.relative_to(out_dir).as_posix()})
    for row in evidence:
        artifacts.append({"step_id": "EVIDENCE", "name": Path(row["path"]).name,
                          "sha256": row["sha256"], "size": row["bytes"],
                          "rel_path": row["outbox_path"]})
    for row in modified:
        artifacts.append({"step_id": "FILES", "name": Path(row["path"]).name,
                          "sha256": row["sha256"], "size": row["bytes"],
                          "rel_path": row["outbox_path"]})

    expected = list(task.get("expected_artifacts") or [])
    produced = {item["name"] for item in artifacts}
    missing = sorted(set(expected) - produced) if expected else []
    status = "SUCCEEDED" if succeeded and not missing else "FAILED"

    next_actions = []
    if status == "SUCCEEDED":
        next_actions = ["只读查看 RESULT.json / PROJECT_REPORT.json",
                        "如需发行，由本地执行 D 模板生成草稿；不自动 push"]
    elif failure["failed_steps"]:
        next_actions = ["由本地控制台对失败步骤执行定向修复",
                        "修复后仍需本地确认；不会自动重放 UNCERTAIN"]
    elif missing:
        next_actions = ["核对缺失的声明产物: %s" % ", ".join(missing)]
    else:
        next_actions = ["由本地控制台查看 N04 RESULT.json 的失败原因"]

    envelope = {
        "schema": contract.RESULT_V2,
        "task_id": task_id,
        "project_id": task["project_id"],
        "engineering_id": task.get("engineering_id"),
        "task_key": task.get("task_key"),
        "input_digest": task.get("input_digest"),
        "policy_digest": task.get("policy_digest"),
        "mode": "WORKFLOW",
        "template": template,
        "status": status,
        "controller_status": n04_status,
        "plan": {"plan_id": "W04-%s" % str(task.get("task_key") or "")[:12],
                 "sha256": task.get("policy_digest"),
                 "steps": [step.get("step_id") for step in n04_result.get("steps") or []]},
        "execution": {
            "started_at": task.get("execution_started_at"),
            "finished_at": hashing.now(),
            "model_launches": 0,
            "reused": bool(outcome.get("reused")),
            "run_id": n04_result.get("run_id"),
            "workspace": os.path.relpath(str(workspace), str(config.workflow_root)).replace("\\", "/"),
            "authorization": outcome.get("authorization") or {},
            "engine": "n04_l04_existing_controller",
        },
        "steps": _steps(n04_result),
        "artifacts": artifacts,
        "declared_expected_artifacts": expected,
        "missing_expected_artifacts": missing,
        "result": {},
        "bridge": {
            "schema": contract.TASK_RESULT_SCHEMA,
            "task_key": task.get("task_key"),
            "engineering_id": task.get("engineering_id"),
            "input_digest": task.get("input_digest"),
            "policy_digest": task.get("policy_digest"),
            "template": template,
            "mode": "WORKFLOW",
            "reused": bool(outcome.get("reused")),
            "source": "N02 draft -> local approval -> N04 fixed template",
        },
        "workflow": {
            "schema": n04_result.get("schema"),
            "result": {"path": "RESULT.json", "sha256": _hash(copied["RESULT.json"]),
                       "bytes": copied["RESULT.json"].stat().st_size},
            "project_report": {
                "path": "PROJECT_REPORT.json",
                "sha256": _hash(copied["PROJECT_REPORT.json"]),
                "bytes": copied["PROJECT_REPORT.json"].stat().st_size},
            "template": template,
            "verification_level": n04_result.get("verification_level"),
            "tests": n04_result.get("tests"),
            "review": n04_result.get("review"),
            "modified_files": modified,
            "evidence": evidence,
        },
        "failure": failure,
        "next_actions": next_actions,
        "limitations": [
            "本轮只使用 Local 与虚拟假 Worker，没有真实在线模型请求。",
            "Local unittest 只在合成工程的独立任务副本中执行；生产工程仍受 "
            "OS_ISOLATION_UNAVAILABLE 约束。",
            "工作流模板固定为 A/B/C/D，不接受远程提供的命令或动作。",
            "不自动批准、不自动修改预算、不自动 push。",
            "UNCERTAIN 由人工核对，绝不自动重放。",
        ],
        "no_online_model": True,
        "no_worker_queue": True,
        "no_auto_approval": True,
        "no_auto_budget_change": True,
        "no_auto_push": True,
    }

    md_path = out_dir / "RESULT.md"
    md_path.write_text(_render_markdown(task, n04_result, envelope),
                       encoding="utf-8", newline="\n")
    artifacts.append({"step_id": "DELIVERY", "name": "RESULT.md",
                      "sha256": _hash(md_path), "size": md_path.stat().st_size,
                      "rel_path": md_path.relative_to(out_dir).as_posix()})
    envelope["result"] = {"path": md_path.relative_to(out_dir).as_posix(),
                          "sha256": _hash(md_path), "bytes": md_path.stat().st_size}
    envelope_path = out_dir / "N02_RESULT.json"
    hashing.write_json(envelope_path, envelope)
    _sums(out_dir)

    bundle = {
        "status": status,
        "controller_status": n04_status,
        "plan_id": envelope["plan"]["plan_id"],
        "plan_sha256": envelope["plan"]["sha256"],
        "template": template,
        "task_key": task.get("task_key"),
        "engineering_id": task.get("engineering_id"),
        "input_digest": task.get("input_digest"),
        "mode": "WORKFLOW",
        "reused": bool(outcome.get("reused")),
        "execution": envelope["execution"],
        "steps": envelope["steps"],
        "artifacts": artifacts,
        "failure": failure,
        "next_actions": next_actions,
        "declared_expected_artifacts": expected,
        "missing_expected_artifacts": missing,
        "result_rel_path": envelope["result"]["path"],
        "result_sha256": envelope["result"]["sha256"],
        "result_bytes": envelope["result"]["bytes"],
        "export_rel_path": envelope_path.relative_to(out_dir).as_posix(),
        "export_sha256": _hash(envelope_path),
        "workflow_result_rel_path": "RESULT.json",
        "workflow_report_rel_path": "PROJECT_REPORT.json",
    }
    index_mod.write(config, store)
    return bundle


def failure(config, task: dict, code: str, reason: str,
            controller_status: str = "NOT_STARTED") -> dict:
    """Write a failure envelope for an exception after APPROVED -> RUNNING.

    This is not an automatic retry: it only records that the one authorised
    execution stopped, so a task never remains RUNNING without a result.
    """
    task_id = task["task_id"]
    out_dir = Path(config.outbox) / task_id
    out_dir.mkdir(parents=True, exist_ok=True)
    envelope = {
        "schema": contract.RESULT_V2,
        "task_id": task_id,
        "project_id": task["project_id"],
        "engineering_id": task.get("engineering_id"),
        "task_key": task.get("task_key"),
        "input_digest": task.get("input_digest"),
        "policy_digest": task.get("policy_digest"),
        "mode": "WORKFLOW",
        "template": (task.get("workflow") or {}).get("template"),
        "status": "FAILED",
        "controller_status": controller_status,
        "plan": {"plan_id": None, "sha256": None, "steps": []},
        "execution": {"model_launches": 0, "reused": False,
                      "authorization": None, "engine": "none"},
        "steps": [],
        "artifacts": [],
        "declared_expected_artifacts": task.get("expected_artifacts") or [],
        "missing_expected_artifacts": task.get("expected_artifacts") or [],
        "result": {},
        "bridge": {"schema": contract.TASK_RESULT_SCHEMA,
                   "task_key": task.get("task_key"),
                   "engineering_id": task.get("engineering_id"),
                   "input_digest": task.get("input_digest"),
                   "policy_digest": task.get("policy_digest"),
                   "mode": "WORKFLOW"},
        "workflow": None,
        "failure": {"failed_steps": [], "summary": code,
                    "detail": str(reason)[:2000]},
        "next_actions": ["查看 RESULT.md 与 N02 日志；修复后由本地人工重新批准或定向修复"],
        "limitations": ["执行器异常，任务已停止；未自动重试。"],
        "no_online_model": True,
        "no_worker_queue": True,
        "no_auto_approval": True,
        "no_auto_budget_change": True,
        "no_auto_push": True,
    }
    md_path = out_dir / "RESULT.md"
    md_path.write_text("# 工作流执行失败\n\n`%s`\n\n%s\n" % (code, reason),
                       encoding="utf-8")
    envelope["result"] = {"path": md_path.relative_to(out_dir).as_posix(),
                          "sha256": _hash(md_path), "bytes": md_path.stat().st_size}
    path = out_dir / "N02_RESULT.json"
    hashing.write_json(path, envelope)
    _sums(out_dir)
    return {"status": "FAILED", "controller_status": controller_status,
            "plan_id": None, "artifacts": [], "result_rel_path":
            envelope["result"]["path"], "result_sha256": envelope["result"]["sha256"],
            "export_rel_path": path.relative_to(out_dir).as_posix(),
            "result_bytes": md_path.stat().st_size, "export_sha256": _hash(path),
            "failure": envelope["failure"], "mode": "WORKFLOW"}


def authorization_failure(config, task: dict, decision: dict) -> dict:
    """Write a truthful failure envelope without starting anything."""
    task_id = task["task_id"]
    out_dir = Path(config.outbox) / task_id
    out_dir.mkdir(parents=True, exist_ok=True)
    envelope = {
        "schema": contract.RESULT_V2,
        "task_id": task_id,
        "project_id": task["project_id"],
        "engineering_id": task.get("engineering_id"),
        "task_key": task.get("task_key"),
        "input_digest": task.get("input_digest"),
        "policy_digest": task.get("policy_digest"),
        "mode": "WORKFLOW",
        "template": (task.get("workflow") or {}).get("template"),
        "status": "FAILED",
        "controller_status": "NOT_STARTED",
        "plan": {"plan_id": None, "sha256": None, "steps": []},
        "execution": {"model_launches": 0, "reused": False,
                      "authorization": decision, "engine": "none"},
        "steps": [],
        "artifacts": [],
        "declared_expected_artifacts": task.get("expected_artifacts") or [],
        "missing_expected_artifacts": task.get("expected_artifacts") or [],
        "result": {},
        "bridge": {"schema": contract.TASK_RESULT_SCHEMA,
                   "task_key": task.get("task_key"),
                   "engineering_id": task.get("engineering_id"),
                   "input_digest": task.get("input_digest"),
                   "policy_digest": task.get("policy_digest"),
                   "mode": "WORKFLOW"},
        "workflow": None,
        "failure": {"failed_steps": [], "summary": decision.get("code") or "AUTHORIZATION_DENIED"},
        "next_actions": ["本地查看授权拒绝原因；不得绕过或自动重试"],
        "limitations": ["授权拒绝，未启动 Local 或任何 Worker。"],
        "no_online_model": True,
        "no_worker_queue": True,
        "no_auto_approval": True,
        "no_auto_budget_change": True,
        "no_auto_push": True,
    }
    md_path = out_dir / "RESULT.md"
    md_path.write_text("# 授权拒绝\n\n%s\n" % json.dumps(decision, ensure_ascii=False,
                                                        indent=2), encoding="utf-8")
    envelope["result"] = {"path": md_path.relative_to(out_dir).as_posix(),
                          "sha256": _hash(md_path), "bytes": md_path.stat().st_size}
    path = out_dir / "N02_RESULT.json"
    hashing.write_json(path, envelope)
    _sums(out_dir)
    return {"status": "FAILED", "controller_status": "NOT_STARTED",
            "plan_id": None, "artifacts": [], "result_rel_path":
            envelope["result"]["path"], "result_sha256": envelope["result"]["sha256"],
            "export_rel_path": path.relative_to(out_dir).as_posix(),
            "result_bytes": md_path.stat().st_size, "export_sha256": _hash(path),
            "failure": envelope["failure"], "mode": "WORKFLOW"}
