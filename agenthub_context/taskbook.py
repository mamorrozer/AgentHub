# -*- coding: utf-8 -*-
"""Standalone task book for a brand-new AI conversation.

The output is self-contained: identity, goal, boundaries, current state, verified
facts, decisions, conflicts, next actions, evidence refs, a reading order and an
explicit "do not trust" list.  No previous chat history is required, and no
summary is presented as an acceptance proof.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from . import claims as cl
from . import config as C
from . import redact
from .util import now_iso, short_sha, truncate


def _ref(row: dict) -> str:
    ref = (row.get("evidence") or [{}])[0]
    path = ref.get("path") or ""
    if ref.get("line_start"):
        return f"{path}#L{ref['line_start']}"
    return path


def _facts(claims: list[dict], klass: str, limit: int = 10) -> list[dict]:
    rows = [c for c in claims if c.get("status") == C.ACTIVE and c.get("class") == klass]
    rows.sort(key=lambda r: (r.get("subject", ""), r.get("claim_id", "")))
    return rows[:limit]


def _stale_rows(claims: list[dict], limit: int = 8) -> list[dict]:
    rows = [c for c in claims if c.get("status") in (C.SUPERSEDED, C.STALE)]
    rows.sort(key=lambda r: (r.get("subject", ""), -cl.version_seq(r)))
    return rows[:limit]


def build(*, project: dict, summary: dict, claims: list[dict], conflicts: dict,
          mode: str = "full") -> dict:
    goal_rows = [c for c in claims if c.get("subject") == "goal.current" and c.get("status") == C.ACTIVE]
    goal = goal_rows[0].get("detail") or goal_rows[0].get("value") if goal_rows else ""
    version = summary.get("current_version") or {}
    status = summary["CURRENT_STATUS"]
    constraints = [c for c in claims if c.get("subject", "").startswith("constraint.") and c.get("status") == C.ACTIVE]
    verified = [r for r in _facts(claims, C.VERIFIED, 16)
                if not r.get("subject", "").startswith("path.")]
    reports = _facts(claims, C.EXECUTOR_REPORT, 8)
    stale = _stale_rows(claims)
    decisions = summary.get("DECISIONS") or []
    issues = summary.get("KNOWN_ISSUES") or []
    next_actions = summary.get("NEXT_ACTIONS") or []
    evidence = summary.get("EVIDENCE_INDEX") or []
    sources = summary.get("sources") or []

    read_order = []
    for row in verified[:4] + reports[:2]:
        ref = _ref(row)
        if ref and ref not in [r["ref"] for r in read_order]:
            read_order.append({"ref": ref, "why": row.get("subject", ""),
                               "lines": (row.get("evidence") or [{}])[0].get("line_start")})
    for src in sorted(sources, key=lambda s: -s.get("bytes", 0))[:2]:
        if src["path"] not in [r["ref"].split("#")[0] for r in read_order]:
            external = src["path"].startswith(("D:", "/", "\\\\"))
            read_order.append({"ref": src["path"], "why":
                               "外部只读输入（按需打开）" if external else "输入源（按需打开）",
                               "lines": None})

    lines: list[str] = []
    add = lines.append
    add(f"# 任务书 · {project.get('name')}")
    add("")
    add(f"- 生成时间：{now_iso()}")
    add(f"- 项目根目录：`{project.get('root')}`")
    add(f"- 上下文存储键：`{project.get('key')}`")
    add(f"- 当前版本：`{version.get('label') or 'UNVERSIONED'}`（seq={version.get('seq', 0)}）")
    add(f"- 输入摘要：`{short_sha(summary.get('input_digest', ''))}`（源文件 {len(sources)} 个）")
    add("- 用法：把本文件整体交给新对话；按“阅读顺序”打开证据，再执行“下一步”。")
    add("")
    add("> 事实分级：[V] 本机重算/可复核 · [R] 执行者报告 · [I] 推测 · [P] 待验证。")
    add("> 本任务书是摘要，不是验收证明；任何验收结论必须按引用打开原文复核。")
    add("")
    add("## 1. 项目目标")
    add("")
    add(goal or "_未登记目标；把用户的最新一句话目标写在这里再开工。_")
    add("")
    add("## 2. 当前状态（结论）")
    add("")
    add(status["headline"])
    add("")
    for item in status["items"]:
        add(f"- {item['label']}：{item['value']}（{item['class']}）")
    metrics = [c for c in claims
               if c.get("status") == C.ACTIVE
               and c.get("subject", "").startswith(("tests.", "acceptance.", "benchmark."))
               and str(c.get("subject", "")).rsplit(".", 1)[-1] in ("passed", "failed", "ran", "errors")]
    if metrics:
        metrics.sort(key=lambda r: (r["subject"], r["claim_id"]))
        add("")
        add("关键计数（当前版本，执行者报告）：" + "；".join(
            f"{m['subject']} = {m.get('value')}" for m in metrics[:6]))
    if status.get("tasks"):
        add("")
        add("| 任务 | 状态 | 类别 | 版本 | 证据 |")
        add("|---|---|---|---|---|")
        for task in status["tasks"][:12]:
            add(f"| {task['task_id']} | {task['status']} | {task['class']} | {task['version']} | {task['ref']} |")
    add("")
    add("## 3. 硬边界（不可越过）")
    add("")
    add("- 不修改正式发行目录、真实历史账本、全局配置。")
    add("- 不读取或写入凭据文件；不把密钥、Cookie、个人信息放进上下文。")
    add("- 不把摘要当作验收证明；引用必须指向原始证据（路径+行号+哈希）。")
    add("- 旧版本结论不得覆盖新版本事实；冲突未解决前不得宣称完成。")
    for row in constraints[:6]:
        add(f"- [R] {truncate(row.get('text') or '', 220)} · {_ref(row)}")
    add("")
    add("## 4. 已验证事实（可本机复核）")
    add("")
    if not verified:
        add("_无：当前所有结论均来自执行者报告。_")
    for row in verified:
        value = row.get("value")
        if isinstance(value, dict):
            value = (value.get("path") or "artifact") + " sha=" + short_sha(value.get("actual", ""))
        add(f"- [V] {row['subject']} = {truncate(str(value), 120)} · `{_ref(row)}`")
    add("")
    add("## 5. 执行者报告（未独立复核）")
    add("")
    if not reports:
        add("_无。_")
    for row in reports[:8]:
        add(f"- [R] {row['subject']} = {truncate(str(row.get('value')), 100)} · `{_ref(row)}`")
    add("")
    add("## 6. 决策记录")
    add("")
    if not decisions:
        add("_无登记决策。_")
    for item in decisions[:8]:
        add(f"- {item['title']}（{item['status']}, {item['class']}, {item['version']}）")
        if item.get("rationale"):
            add(f"  - 理由：{truncate(item['rationale'], 240)}")
        add(f"  - 证据：`{item['ref']}`")
    add("")
    add("## 7. 冲突与已知问题（先处理高优先级）")
    add("")
    if not issues:
        add("_未发现冲突。_")
    for item in issues[:10]:
        add(f"- [{item['severity']}] {item['code']} · {item['subject']}")
        add(f"  - {truncate(item['summary'], 260)}")
        if item.get("ref"):
            add(f"  - 证据：`{item['ref']}`")
    add("")
    add("## 8. 下一步（按顺序执行）")
    add("")
    if not next_actions:
        add("_无登记下一步；先写 3 条可验收动作。_")
    for item in next_actions[:8]:
        add(f"{next_actions.index(item) + 1}. **[{item['priority']}]** {item['text']}")
        if item.get("detail"):
            add(f"   - 依据：{item['basis']}；{truncate(item['detail'], 200)}")
    add("")
    add("## 9. 阅读顺序（只读这些，不要重读历史）")
    add("")
    for idx, entry in enumerate(read_order[:6], 1):
        suffix = f"（行 {entry['lines']}）" if entry.get("lines") else ""
        add(f"{idx}. `{entry['ref']}`{suffix} — {entry['why']}")
    add("")
    add("## 10. 证据索引（节选）")
    add("")
    add("| 类别 | 主题 | 值 | 版本 | 证据 |")
    add("|---|---|---|---|---|")
    for row in evidence[:16]:
        add(f"| {row['class_badge']} | {row['subject']} | {truncate(row['value'], 70)} | {row['version']} | `{row['ref']}` |")
    add("")
    add("## 11. 不要相信（旧版/被替代结论）")
    add("")
    if not stale:
        add("_无。_")
    for row in stale:
        add(f"- [旧版 {cl.label_of(row)}] {row['subject']} = {truncate(str(row.get('value')), 80)} · `{_ref(row)}`")
    add("")
    add("## 12. 接手验收清单")
    add("")
    add("- [ ] 已确认当前版本号与输入摘要，未把旧版结论当现状。")
    add("- [ ] 已打开至少 2 条 [V] 证据核对哈希/内容。")
    add("- [ ] 已处理或明确挂起所有 high 冲突。")
    add("- [ ] 下一步第 1 项有可复核的完成条件。")
    add("- [ ] 未读取凭据文件，未修改发行目录。")
    add("")
    text = "\n".join(lines)
    text, counts = redact.scan(text)
    return {
        "schema": C.SCHEMA_TASKBOOK,
        "project": project,
        "version": version,
        "input_digest": summary.get("input_digest"),
        "mode": mode,
        "text": text,
        "chars": len(text),
        "tokens": C.TOKEN_UNKNOWN,
        "token_note": C.TOKEN_NOTE,
        "refs": [r["ref"] for r in read_order],
        "high_conflicts": [c["id"] for c in conflicts.get("conflicts") or [] if c["severity"] == "high"],
        "redaction": redact.summary(counts),
        "generated_at": now_iso(),
    }


def verify(taskbook: dict, root: str | Path) -> dict:
    """Check that every cited path exists and optional line ranges are in range."""
    root = Path(root).resolve()
    checks = []
    for entry in taskbook.get("refs") or []:
        path_part, _, line_part = entry.partition("#L")
        path = root / path_part
        ok = path.is_file()
        in_range = True
        if ok and line_part:
            try:
                start = int(line_part.split("-")[0])
                total = path.read_text(encoding="utf-8", errors="replace").count("\n") + 1
                in_range = 1 <= start <= total
            except (ValueError, OSError):
                in_range = False
        checks.append({"ref": entry, "exists": ok, "line_in_range": in_range})
    passed = sum(1 for c in checks if c["exists"] and c["line_in_range"])
    return {
        "schema": C.SCHEMA_TASKBOOK + ".verify",
        "checks": checks,
        "passed": passed,
        "total": len(checks),
        "ok": passed == len(checks),
    }
