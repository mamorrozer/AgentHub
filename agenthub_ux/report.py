# -*- coding: utf-8 -*-
"""Task status → failure reasons → artifacts → a short delivery report.

Everything comes from the project's own ``.agenthub_personal/state.json`` plus
the files on disk.  Nothing is "re-run" and no authorization is bypassed: a
failure is reported with the command a person can run to fix it.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from . import identity, paths, projects

SCHEMA = "agenthub.ux.report/1"

DONE = {"DONE", "SUCCEEDED", "COMPLETED"}
FAILED = {"FAILED", "BLOCKED", "ERROR"}
RUNNING = {"RUNNING", "EXECUTING", "STARTED"}

FIXES = [
    ("APPROVAL", "需要本机独立批准（在线模型请求 / 预算）",
     "在项目里用本机命令重新发起并批准；面板不提供批准入口"),
    ("AUTH", "客户端凭据未就绪", "按“AI 客户端”向导确认凭据状态；或先用本地模式跑通"),
    ("BUDGET", "预算或调用次数已用尽", "缩小单步范围 / 降低并行数；在线额度需在本机命令行授予"),
    ("TIMEOUT", "单步超时", "缩小该步范围，或调大该步 timeout 后只重跑这一步"),
    ("TEST", "测试或验收未通过", "先在本机复现该测试；修好后再让同一步重跑"),
    ("ARTIFACT", "产物缺失或摘要不符", "检查工作目录写权限与产物路径；不要只补一个空文件"),
    ("MODEL", "模型或客户端不可用", "改用本地模式，或确认客户端 CLI 可执行（diagnose --json）"),
    ("LOCK", "共享文件被并行任务占用", "停掉占用的那一路，或按所有权串行重跑"),
    ("PORT", "端口被占用", "set AGENTHUB_PANEL_PORT=8781 后重启控制台"),
    ("PERMISSION", "文件或目录权限不足", "把项目移到可写目录；或用属性检查后修复 ACL"),
]


def _fix_for(reason_code: str, error: str) -> dict:
    blob = ("%s %s" % (reason_code or "", error or "")).upper()
    for token, label, action in FIXES:
        if token in blob:
            return {"label": label, "action": action}
    return {"label": "见该步错误信息",
            "action": "打开该步详情核对 error 原文；修好后只重跑这一步，不要整批重跑"}


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _artifact(project: Path, entry, budget: int = 4 * 1024 * 1024) -> dict:
    if isinstance(entry, dict):
        rel = entry.get("path") or entry.get("rel_path") or ""
        recorded = entry.get("sha256") or ""
        size = entry.get("size")
    else:
        rel, recorded, size = str(entry), "", None
    path = (project / rel) if rel else None
    exists = bool(path and path.is_file())
    actual = None
    if exists and path.stat().st_size <= budget:
        try:
            actual = _digest(path)
        except OSError:
            actual = None
    return {
        "path": rel,
        "exists": exists,
        "bytes": path.stat().st_size if exists else (size or 0),
        "sha256_short": (actual or recorded or "")[:12],
        "verified": bool(exists and (not recorded or (actual or "") == recorded)),
        "hashed": actual is not None,
    }


def build(project: str) -> dict:
    root = projects.resolve(project)
    state = projects._state(root)
    steps = [s for s in (state.get("steps") or []) if isinstance(s, dict)]
    counts = {"total": len(steps), "done": 0, "failed": 0, "running": 0, "pending": 0}
    failures, artifacts, running = [], [], []
    for step in steps:
        status = str(step.get("status") or "").upper()
        if status in DONE:
            counts["done"] += 1
        elif status in FAILED:
            counts["failed"] += 1
        elif status in RUNNING:
            counts["running"] += 1
            running.append({"step_id": step.get("step_id"), "title": step.get("title"),
                            "agent": step.get("agent")})
        else:
            counts["pending"] += 1
        if status in FAILED:
            failures.append({
                "step_id": step.get("step_id"),
                "title": step.get("title"),
                "agent": step.get("agent"),
                "role": step.get("role"),
                "reason_code": step.get("reason_code") or "",
                "error": (step.get("error") or "")[:400],
                "attempt": step.get("attempt"),
                "fix": _fix_for(step.get("reason_code") or "", step.get("error") or ""),
            })
        for entry in (step.get("artifacts") or []):
            item = _artifact(root, entry)
            item.update({"step_id": step.get("step_id"), "title": step.get("title")})
            artifacts.append(item)
    ok = counts["total"] and counts["failed"] == 0 and counts["running"] == 0 \
        and counts["done"] == counts["total"]
    doc = {
        "schema": SCHEMA,
        "project": str(root),
        "name": root.name,
        "goal": (state.get("goal") or "")[:200],
        "mode": state.get("mode") or "",
        "updated_at": state.get("updated_at") or "",
        "generated_at": identity.now(),
        "counts": counts,
        "complete": bool(ok),
        "failures": failures,
        "artifacts": artifacts,
        "running": running,
        "next_steps": _next_steps(counts, failures, artifacts),
        "report_md": "",
    }
    doc["report_md"] = render(doc)
    return doc


def render(doc: dict) -> str:
    counts = doc["counts"]
    lines = ["# 交付报告 · %s" % doc["name"]]
    if doc.get("goal"):
        lines.append("目标：%s" % doc["goal"])
    lines.append("")
    lines.append("- 状态：%d/%d 完成，%d 失败，%d 运行中，%d 待执行" % (
        counts["done"], counts["total"], counts["failed"], counts["running"], counts["pending"]))
    lines.append("- 结论：%s" % ("全部完成且无失败" if doc["complete"] else
                                ("存在失败步骤，未交付" if counts["failed"] else "尚未完成")))
    if doc["failures"]:
        lines.append("")
        lines.append("## 失败与修复")
        for item in doc["failures"]:
            lines.append("- `%s` %s（%s）" % (item["step_id"], item["title"], item["agent"]))
            lines.append("  - 原因：%s %s" % (item["reason_code"], item["error"]))
            lines.append("  - 修复：%s — %s" % (item["fix"]["label"], item["fix"]["action"]))
    if doc["artifacts"]:
        lines.append("")
        lines.append("## 产物（%d）" % len(doc["artifacts"]))
        for item in doc["artifacts"]:
            lines.append("- `%s` · %s · %s%s" % (
                item["path"],
                "存在" if item["exists"] else "缺失",
                _size(item["bytes"]),
                "" if item["verified"] else " · 未通过完整性校验"))
    else:
        lines.append("")
        lines.append("产物：无")
    if doc.get("next_steps"):
        lines.append("")
        lines.append("## 下一步")
        for step in doc["next_steps"]:
            lines.append("- %s" % step)
    return "\n".join(lines) + "\n"


def _size(value) -> str:
    try:
        n = float(value or 0)
    except (TypeError, ValueError):
        return "-"
    if n > 1024 * 1024:
        return "%.1f MB" % (n / 1024 / 1024)
    if n > 1024:
        return "%.1f KB" % (n / 1024)
    return "%d B" % int(n)


def _next_steps(counts: dict, failures: list, artifacts: list) -> list[str]:
    steps = []
    if counts["failed"]:
        steps.append("按上面的“修复”逐条处理失败步骤；不要整批重跑。")
    if counts["running"]:
        steps.append("有步骤仍在运行：等它结束再判断，不要同时改文件。")
    if counts["pending"] and not counts["running"]:
        steps.append("还有待执行步骤：回到首页确认计划后继续执行。")
    missing = [a for a in artifacts if not a["exists"]]
    if missing:
        steps.append("补齐缺失产物：%s" % ", ".join(a["path"] for a in missing[:4]))
    if not steps:
        if counts["done"] == counts["total"] and counts["total"]:
            steps.append("任务已完成：把 RESULT 与产物一起交付，再进入下一个目标。")
        else:
            steps.append("先在首页写目标并生成计划。")
    steps.append("需要诊断整体环境：agenthub.cmd doctor")
    return steps


def write(project: str, path: Path | None = None) -> dict:
    doc = build(project)
    target = path or (paths.ensure_state_dir() / ("report-%s-%s.md" % (
        Path(doc["project"]).name, time.strftime("%Y%m%d-%H%M%S"))))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(doc["report_md"], encoding="utf-8")
    doc["path"] = str(target)
    return doc


def json_dump(doc: dict, path: Path | None = None) -> Path:
    target = path or (paths.ensure_state_dir() / ("report-%s.json" % Path(doc["project"]).name))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target
