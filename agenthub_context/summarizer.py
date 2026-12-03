# -*- coding: utf-8 -*-
"""Deterministic project summary: CURRENT_STATUS / DECISIONS / KNOWN_ISSUES /
NEXT_ACTIONS / EVIDENCE_INDEX.

Every row is derived from claims (structured evidence), never written by a
model.  The five documents are the *only* project state this service declares;
the task ledger, memory store and session index remain the authorities and are
read, not duplicated.
"""
from __future__ import annotations

from typing import Iterable

from . import claims as cl
from . import config as C
from .util import canonical_json, now_iso, sha256_text, short_sha, truncate


def _ref(row: dict) -> str:
    ref = (row.get("evidence") or [{}])[0]
    path = ref.get("path") or ""
    start = ref.get("line_start")
    return f"{path}#L{start}" if start else path


def _pick_latest(rows: Iterable[dict]) -> dict | None:
    ordered = cl.sort_newest(rows)
    return ordered[0] if ordered else None


def _task_status(claims: list[dict]) -> list[dict]:
    rows = [c for c in claims
            if c.get("subject", "").startswith("task.")
            and c.get("subject", "").endswith(".status")
            and c.get("status") == C.ACTIVE]
    best: dict[str, dict] = {}
    for row in rows:
        task_id = row["subject"].split(".")[1] if row["subject"].count(".") >= 2 else row["subject"]
        rank = (C.CLASS_RANK.get(row.get("class"), 9), -cl.version_seq(row))
        if task_id not in best or rank < best[task_id][0]:
            best[task_id] = (rank, row)
    out = []
    for task_id, (_, row) in sorted(best.items()):
        out.append({
            "task_id": task_id,
            "status": row.get("value"),
            "class": row.get("class"),
            "version": cl.label_of(row),
            "ref": _ref(row),
        })
    return out


def _decisions(claims: list[dict]) -> list[dict]:
    rows = [c for c in claims if c.get("subject", "").startswith("decision.")]
    active_rows = [c for c in rows if c.get("status") == C.ACTIVE]
    out = []
    for row in sorted(active_rows, key=lambda r: r["subject"]):
        out.append({
            "id": row["claim_id"],
            "title": truncate(row.get("text") or row["subject"], 160),
            "status": "ACTIVE" if str(row.get("value")).upper() in ("ACTIVE", "ACCEPTED", "ADOPTED", "TRUE") else str(row.get("value")),
            "rationale": truncate(row.get("detail") or "", 300),
            "class": row.get("class"),
            "version": cl.label_of(row),
            "superseded_count": sum(1 for c in rows
                                    if c["subject"] == row["subject"] and c.get("status") == C.SUPERSEDED),
            "ref": _ref(row),
        })
    return out


def _issues(claims: list[dict], conflicts: dict) -> list[dict]:
    out = []
    for row in claims:
        if row.get("subject", "").startswith("issue.") and row.get("status") == C.ACTIVE:
            out.append({
                "code": "EXECUTOR_REPORTED_ISSUE",
                "severity": row.get("severity") or "medium",
                "subject": row["subject"],
                "summary": truncate(row.get("text") or "", 300),
                "class": row.get("class"),
                "version": cl.label_of(row),
                "ref": _ref(row),
            })
    for item in conflicts.get("conflicts") or []:
        out.append({
            "code": item["code"],
            "severity": item["severity"],
            "subject": item["subject"],
            "summary": item["summary"],
            "class": "CONFLICT",
            "version": "/".join(sorted({v for v in item.get("versions") or [] if v})) or "",
            "ref": (item.get("evidence") or [{}])[0].get("path", ""),
            "conflict_id": item["id"],
        })
    out.sort(key=lambda x: ({"high": 0, "medium": 1, "low": 2}.get(x["severity"], 3), x["code"]))
    return out


PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


def _next_actions(claims: list[dict], conflicts: dict, version: dict, limit: int = 12) -> list[dict]:
    rows = [c for c in claims if c.get("subject", "").startswith("next.") and c.get("status") == C.ACTIVE]
    out = []
    for row in rows:
        out.append({
            "id": row["claim_id"],
            "text": truncate(row.get("text") or "", 220),
            "priority": str(row.get("value") or "P1"),
            "basis": "recorded_next_step",
            "detail": truncate(row.get("detail") or "", 160),
            "ref": _ref(row),
        })
    for item in conflicts.get("conflicts") or []:
        if item["severity"] != "high" and item["code"] not in (C.STALE_VERSION, C.PATH_MISSING):
            continue
        text = {
            C.CONTRADICTION: "解决互相矛盾的报告：%s" % item["subject"],
            C.VERSION_CONTRADICTION: "确认版本差异结论：%s 以 %s 为准" % (item["subject"], version.get("label") or "当前版本"),
            C.STALE_VERSION: "重新验证过期结论：%s" % item["subject"],
            C.ARTIFACT_HASH_MISMATCH: "修复产物哈希不符：%s" % item.get("artifact", ""),
            C.ARTIFACT_MISSING: "补齐缺失产物：%s" % item.get("artifact", ""),
            C.PATH_MISSING: "更新失效路径引用：%s" % item["subject"],
        }.get(item["code"], "处理 %s：%s" % (item["code"], item["subject"]))
        out.append({
            "id": "ACT-" + sha256_text(canonical_json([item["id"], "derived"]))[:8],
            "text": text,
            "priority": "P0" if item["severity"] == "high" else "P1",
            "basis": "conflict:%s" % item["code"],
            "detail": item["resolution"],
            "ref": (item.get("evidence") or [{}])[0].get("path", ""),
        })
    # determinism: dedupe by text, then priority + id
    seen: dict[str, dict] = {}
    for row in out:
        seen.setdefault(row["text"], row)
    ordered = sorted(seen.values(), key=lambda x: (PRIORITY_RANK.get(x["priority"], 9), x["id"]))
    return ordered[:limit]


def _evidence_index(claims: list[dict], limit: int = 80) -> list[dict]:
    rows = [c for c in claims if c.get("status") == C.ACTIVE]
    rows.sort(key=lambda r: (C.CLASS_RANK.get(r.get("class"), 9),
                             r.get("subject", ""), r.get("claim_id", "")))
    out = []
    for row in rows[:limit]:
        value = row.get("value")
        if isinstance(value, dict):
            value_text = value.get("path") or canonical_json(value)[:80]
        else:
            value_text = str(value)
        out.append({
            "claim_id": row["claim_id"],
            "class": row.get("class"),
            "class_badge": cl.class_badge(row.get("class", "")),
            "subject": row.get("subject"),
            "predicate": row.get("predicate"),
            "value": truncate(value_text, 100),
            "version": cl.label_of(row),
            "ref": _ref(row),
            "sha": short_sha(row.get("evidence", [{}])[0].get("sha256", "")),
        })
    return out


def build(*, project: dict, sources: list[dict], claims: list[dict], conflicts: dict,
          version: dict, scan_meta: dict | None = None) -> dict:
    scan_meta = scan_meta or {}
    tasks = _task_status(claims)
    completed = [t for t in tasks if str(t["status"]).upper() in ("COMPLETED", "COMPLETED_WITH_KNOWN_LIMITS", "DONE", "PASS")]
    failed = [t for t in tasks if str(t["status"]).upper() in ("FAILED", "ERROR", "BLOCKED")]
    counts = {
        "sources": len(sources),
        "claims": len(claims),
        "active": sum(1 for c in claims if c.get("status") == C.ACTIVE),
        "superseded": sum(1 for c in claims if c.get("status") == C.SUPERSEDED),
        "stale": sum(1 for c in claims if c.get("status") == C.STALE),
        "verified": sum(1 for c in claims if c.get("class") == C.VERIFIED and c.get("status") == C.ACTIVE),
        "executor_report": sum(1 for c in claims if c.get("class") == C.EXECUTOR_REPORT and c.get("status") == C.ACTIVE),
        "inferred": sum(1 for c in claims if c.get("class") == C.INFERRED and c.get("status") == C.ACTIVE),
        "pending": sum(1 for c in claims if c.get("class") == C.PENDING and c.get("status") == C.ACTIVE),
        "conflicts": len(conflicts.get("conflicts") or []),
        "conflicts_high": sum(1 for c in conflicts.get("conflicts") or [] if c["severity"] == "high"),
        "tasks": len(tasks),
    }
    verified_ratio = round(counts["verified"] / max(1, counts["active"]), 4)
    headline = (
        f"{project.get('name')} @ {version.get('label') or 'UNVERSIONED'}："
        f"{len(completed)} 个已完成任务、{len(failed)} 个失败；"
        f"已验证事实 {counts['verified']} / {counts['active']} 条，"
        f"{counts['conflicts']} 个冲突（高 {counts['conflicts_high']}）"
    )
    status_items = [
        {"label": "当前源码/报告版本", "value": version.get("label") or "UNVERSIONED",
         "class": C.VERIFIED if version.get("seq") else C.INFERRED,
         "note": "由 source_version / VERSION.json 决定，旧版结论自动降级"},
        {"label": "已完成任务", "value": f"{len(completed)} / {len(tasks)}", "class": C.EXECUTOR_REPORT},
        {"label": "失败/阻塞任务", "value": str(len(failed)), "class": C.EXECUTOR_REPORT},
        {"label": "已验证事实占比", "value": f"{verified_ratio:.1%}", "class": C.INFERRED,
         "note": "仅统计 catalogue 中可本机重算的条目"},
        {"label": "待处理冲突", "value": f"{counts['conflicts']}（高 {counts['conflicts_high']}）",
         "class": C.VERIFIED, "note": "由 claims 交叉比对得出"},
        {"label": "过期结论（旧版保留）", "value": str(counts["stale"] + counts["superseded"]),
         "class": C.VERIFIED, "note": "不进入当前上下文结论区"},
    ]
    summary = {
        "schema": C.SCHEMA_SUMMARY,
        "project": {
            "key": project.get("key"), "name": project.get("name"),
            "root": project.get("root"),
        },
        "input_digest": sha256_text(canonical_json([
            [s["path"], s["sha256"]] for s in sorted(sources, key=lambda x: x["path"])
        ])),
        "current_version": dict(version),
        "counts": counts,
        "CURRENT_STATUS": {
            "headline": headline,
            "items": status_items,
            "tasks": tasks,
            "confidence": "REVIEW_REQUIRED" if counts["conflicts_high"] else "NORMAL",
        },
        "DECISIONS": _decisions(claims),
        "KNOWN_ISSUES": _issues(claims, conflicts),
        "NEXT_ACTIONS": _next_actions(claims, conflicts, version),
        "EVIDENCE_INDEX": _evidence_index(claims),
        "sources": [
            {"path": s["path"], "kind": s["kind"], "sha256": s["sha256"],
             "short": short_sha(s["sha256"]), "bytes": s["bytes"], "chars": s["chars"],
             "version": (s.get("version") or {}).get("label", "")}
            for s in sorted(sources, key=lambda x: x["path"])
        ],
        "scan": {
            "reused_sources": scan_meta.get("reused_sources", 0),
            "parsed_sources": scan_meta.get("parsed_sources", 0),
            "notes": (scan_meta.get("notes") or [])[:20],
        },
        "generated_at": now_iso(),
    }
    return summary


# --------------------------------------------------------------------------- render
def render_status(summary: dict) -> str:
    s = summary["CURRENT_STATUS"]
    lines = [
        "# CURRENT_STATUS",
        "",
        s["headline"],
        "",
        "| 项目 | 值 | 类别 | 说明 |",
        "|---|---|---|---|",
    ]
    for item in s["items"]:
        lines.append("| %s | %s | %s | %s |" % (
            item["label"], item["value"], item["class"], item.get("note", "")))
    lines += ["", "## 任务", "", "| 任务 | 状态 | 类别 | 版本 | 证据 |", "|---|---|---|---|---|"]
    for task in s["tasks"][:20]:
        lines.append("| %s | %s | %s | %s | %s |" % (
            task["task_id"], task["status"], task["class"], task["version"], task["ref"]))
    lines += ["", f"置信等级：{s['confidence']}",
              f"输入摘要：{short_sha(summary['input_digest'])}",
              f"生成时间：{summary['generated_at']}", ""]
    return "\n".join(lines)


def render_decisions(summary: dict) -> str:
    lines = ["# DECISIONS", ""]
    if not summary["DECISIONS"]:
        lines.append("_尚无决策记录。_")
    for item in summary["DECISIONS"]:
        lines.append(f"## {item['title']}")
        lines.append("")
        lines.append(f"- 状态：{item['status']}  类别：{item['class']}  版本：{item['version']}")
        if item["rationale"]:
            lines.append(f"- 理由：{item['rationale']}")
        lines.append(f"- 证据：{item['ref']}")
        if item["superseded_count"]:
            lines.append(f"- 该主题有 {item['superseded_count']} 条旧结论被降级")
        lines.append("")
    return "\n".join(lines)


def render_issues(summary: dict) -> str:
    lines = ["# KNOWN_ISSUES", ""]
    if not summary["KNOWN_ISSUES"]:
        lines.append("_未发现冲突或登记问题。_")
    lines += ["| 级别 | 代码 | 主题 | 摘要 | 证据 |", "|---|---|---|---|---|"]
    for item in summary["KNOWN_ISSUES"]:
        lines.append("| %s | %s | %s | %s | %s |" % (
            item["severity"], item["code"], item["subject"],
            item["summary"].replace("|", "/"), item["ref"]))
    lines.append("")
    return "\n".join(lines)


def render_next(summary: dict) -> str:
    lines = ["# NEXT_ACTIONS", ""]
    if not summary["NEXT_ACTIONS"]:
        lines.append("_无登记下一步；先补计划。_")
    for item in summary["NEXT_ACTIONS"]:
        lines.append(f"- **[{item['priority']}]** {item['text']}")
        if item.get("detail"):
            lines.append(f"  - 依据：{item['basis']}；{item['detail']}")
        else:
            lines.append(f"  - 依据：{item['basis']}")
    lines.append("")
    return "\n".join(lines)


def render_evidence(summary: dict) -> str:
    lines = [
        "# EVIDENCE_INDEX",
        "",
        "类别标记：[V] 已验证（本机重算）  [R] 执行者报告  [I] 推测  [P] 待验证",
        "行号引用格式：`path#Lstart-Lend`；摘要不是验收证明，复核请打开原文件。",
        "",
        "| 类别 | 主题 | 值 | 版本 | 证据 |",
        "|---|---|---|---|---|",
    ]
    for row in summary["EVIDENCE_INDEX"]:
        lines.append("| %s | %s | %s | %s | %s |" % (
            row["class_badge"], row["subject"], row["value"].replace("|", "/"),
            row["version"], row["ref"]))
    lines += ["", "## 输入源", "", "| 路径 | 类型 | 大小 | 版本 | sha256 |", "|---|---|---|---|---|"]
    for src in summary["sources"]:
        lines.append("| %s | %s | %s | %s | %s |" % (
            src["path"], src["kind"], src["bytes"], src["version"], src["short"]))
    lines.append("")
    return "\n".join(lines)


def render_all(summary: dict) -> dict[str, str]:
    return {
        "CURRENT_STATUS.md": render_status(summary),
        "DECISIONS.md": render_decisions(summary),
        "KNOWN_ISSUES.md": render_issues(summary),
        "NEXT_ACTIONS.md": render_next(summary),
        "EVIDENCE_INDEX.md": render_evidence(summary),
    }
