# -*- coding: utf-8 -*-
"""Minimal-necessary-context packer.

A pack answers one task, under a character budget, from the current summary and
claim set.  It never dumps a project: conclusions come first, every row carries
a `path#Lx-Ly` reference, and raw text is fetched on demand through `retrieve`.

Two modes are first-class:

* ``full``    — complete handoff (goal, version, decisions, issues, next, refs)
* ``compact`` — low-cost default; conclusions + refs only
* ``minimal`` — a single screen for a tiny fix
"""
from __future__ import annotations

import math
from typing import Iterable

from . import claims as cl
from . import config as C
from .util import canonical_json, now_iso, sha256_text, short_sha, terms, truncate

SECTION_TITLES = {
    "task": "任务",
    "status": "当前状态",
    "version": "版本与新鲜度",
    "verified": "已验证事实",
    "decisions": "决策",
    "issues": "冲突与已知问题",
    "next": "下一步",
    "refs": "证据引用（路径#行号）",
    "retrieval": "按需检索（不要重读全文）",
}

LEGEND = ("事实分级：[V] 本机重算/可复核 · [R] 执行者报告 · [I] 推测 · [P] 待验证。"
          "摘要不是验收证明；复核请按路径+行号打开原文。")


def normalize_kind(kind: str) -> str:
    low = (kind or "").strip().lower()
    low = C.KIND_ALIASES.get(low, low)
    return low if low in C.KIND_PROFILES else C.DEFAULT_PROFILE


def normalize_mode(mode: str) -> str:
    low = (mode or "").strip().lower()
    low = C.MODE_ALIASES.get(low, low)
    return low if low in C.MODES else C.DEFAULT_MODE


def _ref(row: dict) -> str:
    ref = (row.get("evidence") or [{}])[0]
    path = ref.get("path") or ""
    start, end = ref.get("line_start"), ref.get("line_end")
    if start and end and end != start:
        return f"{path}#L{start}-L{end}"
    if start:
        return f"{path}#L{start}"
    return path


def _score(row: dict, query: set[str], kind: str) -> float:
    text = " ".join([row.get("subject", ""), str(row.get("value")), row.get("text", ""),
                     row.get("detail", "")])
    overlap = len(query & terms(text))
    score = overlap * 10.0
    score += {C.VERIFIED: 6, C.EXECUTOR_REPORT: 3, C.INFERRED: 1, C.PENDING: 0}.get(row.get("class"), 0)
    if row.get("subject", "").startswith("artifact."):
        score += 4 if kind in ("develop", "fix", "test", "verify") else 0
    if row.get("subject", "").startswith(("task.", "tests.", "acceptance.")):
        score += 3
    return score


def _section_task(ctx: dict) -> str:
    lines = [f"任务类型：{ctx['kind']}"]
    if ctx.get("task_text"):
        lines.append(ctx["task_text"].strip())
    elif ctx.get("question"):
        lines.append("问题：" + ctx["question"].strip())
    top = (ctx["summary"].get("NEXT_ACTIONS") or [{}])[0]
    if not ctx.get("task_text") and not ctx.get("question") and top.get("text"):
        lines.append("未显式给出任务；按最高优先级下一步执行：" + top["text"])
    if ctx.get("focus_paths"):
        lines.append("重点关注：" + ", ".join(ctx["focus_paths"][:6]))
    lines.append("读取规则：先读本包结论；需要原文时按“路径#行号”打开，不要重读历史对话。")
    return "\n".join(lines)


def _section_status(ctx: dict) -> str:
    summary = ctx["summary"]
    status = summary["CURRENT_STATUS"]
    lines = [status["headline"]]
    for item in status["items"][:5]:
        lines.append(f"- {item['label']}：{item['value']}（{item['class']}）")
    tasks = status.get("tasks") or []
    if tasks:
        lines.append("- 任务账本摘要：" + "，".join(
            f"{t['task_id']}={t['status']}" for t in tasks[:8]))
    return "\n".join(lines)


def _section_version(ctx: dict) -> str:
    version = ctx["version"]
    current = ctx["current"]
    counts = current.get("counts") or {}
    lines = [
        f"- 当前版本：{version.get('label') or 'UNVERSIONED'}（seq={version.get('seq', 0)}）",
        f"- 输入摘要：{short_sha(ctx['input_digest'])}；源文件 {counts.get('sources', 0)} 个",
        f"- 旧版结论：已降级 {counts.get('superseded', 0)} 条，过期未替代 {counts.get('stale', 0)} 条",
        "- 规则：新版事实不被旧版覆盖；旧结论只保留在证据索引中。",
    ]
    return "\n".join(lines)


def _section_verified(ctx: dict) -> str:
    rows = [c for c in ctx["claims"] if c.get("status") == C.ACTIVE and c.get("class") == C.VERIFIED
            and not c.get("subject", "").startswith("path.")]
    rows.sort(key=lambda r: (-_score(r, ctx["query"], ctx["kind"]), r["subject"]))
    if not rows:
        return "- 当前没有本机可复核的事实；全部结论仅为执行者报告。"
    out = []
    seen = set()
    for row in rows:
        value = row.get("value")
        if isinstance(value, dict):
            distinct = value.get("actual") or value.get("path") or ""
            key = (row["subject"], distinct)
            label = value.get("path") or "artifact"
            if value.get("declared") and value.get("actual") and value["declared"] != value["actual"]:
                label += "（声明≠实际，见冲突）"
            label += f" sha={short_sha(value.get('actual', ''))}"
        else:
            key = (row["subject"], str(value))
            label = truncate(str(value), 90)
        if key in seen:
            continue
        seen.add(key)
        out.append(f"- {ctx_badge(row)} {row['subject']} = {label} · {_ref(row)}")
        if len(out) >= ctx["caps"]["verified"]:
            break
    return "\n".join(out)


def ctx_badge(row: dict) -> str:
    return cl.class_badge(row.get("class", ""))


def _section_decisions(ctx: dict) -> str:
    rows = ctx["summary"].get("DECISIONS") or []
    if not rows:
        return "- 无登记决策"
    out = []
    for row in rows[:ctx["caps"]["decisions"]]:
        line = f"- {row['title']} [{row['status']}] ({row['class']}, {row['version']})"
        if row.get("rationale"):
            line += f" — {truncate(row['rationale'], 140)}"
        line += f" · {row['ref']}"
        out.append(line)
    return "\n".join(out)


def _section_issues(ctx: dict) -> str:
    rows = ctx["summary"].get("KNOWN_ISSUES") or []
    if not rows:
        return "- 未发现冲突；仍应按 refs 抽查关键证据"
    out = []
    for row in rows[:ctx["caps"]["issues"]]:
        out.append(f"- [{row['severity']}] {row['code']} {row['subject']}：{truncate(row['summary'], 160)}")
    return "\n".join(out)


def _section_next(ctx: dict) -> str:
    rows = ctx["summary"].get("NEXT_ACTIONS") or []
    if not rows:
        return "- 无登记下一步；先写计划"
    out = []
    for row in rows[:ctx["caps"]["next"]]:
        line = f"- [{row['priority']}] {row['text']}"
        if row.get("detail"):
            line += f"（{truncate(row['detail'], 100)}）"
        out.append(line)
    return "\n".join(out)


def _section_refs(ctx: dict) -> str:
    rows = ctx.get("packed_claims") or []
    if not rows:
        return "- 无引用"
    out = []
    for row in rows[:ctx["caps"]["refs"]]:
        out.append(f"- {ctx_badge(row)} {row['subject']} · {_ref(row)} · sha={short_sha((row.get('evidence') or [{}])[0].get('sha256', ''))}")
    return "\n".join(out)


def _section_retrieval(ctx: dict) -> str:
    lines = [
        "- 原文检索：`python -X utf8 -m agenthub_context retrieve --root <project> --query <关键词> --paths <path>`",
        "- 只读需要的行区间；大日志不进入上下文。",
    ]
    big = sorted((s for s in ctx["sources"] if s.get("chars", 0) > 8 * 1024),
                 key=lambda s: -s.get("chars", 0))[:5]
    if big:
        lines.append("- 大文件（按需打开，不整段注入）：")
        for src in big:
            lines.append(f"  - {src['path']} · {src['chars']} 字符 · {src['kind']}")
    return "\n".join(lines)


BUILDERS = {
    "task": _section_task,
    "status": _section_status,
    "version": _section_version,
    "verified": _section_verified,
    "decisions": _section_decisions,
    "issues": _section_issues,
    "next": _section_next,
    "refs": _section_refs,
    "retrieval": _section_retrieval,
}


def _estimated_tokens(chars: int) -> dict:
    low = int(math.ceil(chars / C.EST_CHARS_PER_TOKEN_HIGH))
    high = int(math.ceil(chars / C.EST_CHARS_PER_TOKEN_LOW))
    return {
        "kind": "RANGE",
        "low": low,
        "high": high,
        "basis": C.EST_BAND_LABEL,
        "chars_per_token": [C.EST_CHARS_PER_TOKEN_LOW, C.EST_CHARS_PER_TOKEN_HIGH],
        "note": "粗估区间，不是计量；不得据此宣称节省比例",
    }


def build(*, project: dict, summary: dict, claims: list[dict], conflicts: dict,
          kind: str = "plan", mode: str = C.DEFAULT_MODE, task_text: str = "",
          question: str = "", budget_chars: int | None = None,
          focus_paths: list[str] | None = None, measured_tokens: dict | None = None,
          sources: list[dict] | None = None) -> dict:
    kind = normalize_kind(kind)
    mode = normalize_mode(mode)
    base_budget = int(budget_chars or C.DEFAULT_BUDGET_CHARS)
    budget = int(round(base_budget * C.MODE_BUDGET_FACTOR[mode]))
    budget = max(C.MIN_BUDGET_CHARS, min(C.MAX_BUDGET_CHARS, budget))

    query = terms(task_text + " " + question + " " + " ".join(focus_paths or []))
    ctx = {
        "kind": kind, "mode": mode, "task_text": task_text, "question": question,
        "focus_paths": list(focus_paths or []), "summary": summary,
        "claims": claims, "conflicts": conflicts, "sources": sources or summary.get("sources") or [],
        "version": summary.get("current_version") or {},
        "current": summary, "input_digest": summary.get("input_digest", ""),
        "query": query, "packed_claims": [],
        "caps": {"verified": 20 if mode == "full" else (10 if mode == "compact" else 6),
                 "decisions": 10 if mode == "full" else (6 if mode == "compact" else 4),
                 "issues": 14 if mode == "full" else (8 if mode == "compact" else 5),
                 "next": 12 if mode == "full" else (8 if mode == "compact" else 5),
                 "refs": 24 if mode == "full" else (16 if mode == "compact" else 8)},
    }
    ctx["packed_claims"] = _select_claims(ctx, limit=ctx["caps"]["refs"])

    header = (
        f"# AgentHub 上下文包 · {project.get('name')}\n"
        f"kind={kind} · mode={mode} · version={ctx['version'].get('label') or 'UNVERSIONED'} · "
        f"budget={budget} chars · input={short_sha(ctx['input_digest'])}\n"
        f"{LEGEND}\n"
    )
    parts = [header]
    used = len(header)
    sections: list[dict] = []
    dropped: list[str] = []
    truncated_any = False

    for name in C.KIND_PROFILES[kind]:
        builder = BUILDERS.get(name)
        if not builder:
            continue
        body = builder(ctx).strip()
        if not body:
            continue
        title = SECTION_TITLES.get(name, name)
        head = f"\n## {title}\n"
        room = budget - used - len(head) - 2
        if room < 80:
            dropped.append(name)
            continue
        was_truncated = False
        if len(body) > room:
            body = truncate(body, room, " …[省略 {n} 字符]")
            was_truncated = True
            truncated_any = True
        block = head + body + "\n"
        parts.append(block)
        used += len(block)
        sections.append({"name": name, "title": title, "chars": len(block),
                         "truncated": was_truncated})

    text = "".join(parts)
    packed_chars = len(text)
    raw_chars = sum(int(s.get("chars", 0) or 0) for s in ctx["sources"]) \
        + len(canonical_json(claims))
    source_file_chars = sum(int(s.get("bytes", 0) or 0) for s in ctx["sources"])
    need = []
    for row in ctx["packed_claims"]:
        for ref in row.get("evidence") or []:
            if not ref.get("path"):
                continue
            need.append({
                "path": ref["path"],
                "lines": (f"{ref.get('line_start')}-{ref.get('line_end')}"
                          if ref.get("line_start") else ""),
                "why": row.get("subject"),
                "sha256": ref.get("sha256"),
            })
    seen = set()
    need = [n for n in need if not (n["path"], n["lines"], n["why"]) in seen
            and not seen.add((n["path"], n["lines"], n["why"]))]

    seed = canonical_json([project.get("key"), kind, mode, task_text, question,
                           summary.get("input_digest"), budget, focus_paths or []])
    pack = {
        "schema": C.SCHEMA_PACK,
        "pack_id": sha256_text(seed)[:16],
        "project": {"key": project.get("key"), "name": project.get("name"), "root": project.get("root")},
        "kind": kind,
        "mode": mode,
        "task_text": task_text,
        "question": question,
        "version": ctx["version"],
        "input_digest": summary.get("input_digest"),
        "budget_chars": budget,
        "text": text,
        "sections": sections,
        "dropped": dropped,
        "truncated": truncated_any,
        "need": need[:16],
        "sizes": {
            "raw_chars": raw_chars,
            "packed_chars": packed_chars,
            "packed_bytes": len(text.encode("utf-8")),
            "ratio": round(packed_chars / max(1, raw_chars), 4),
            "source_file_bytes": source_file_chars,
            "basis": {
                "definition": "raw = 全部已摄入源文件字符 + 全部 claims 规范化 JSON；"
                              "不含未索引的仓库全文，故比值只描述本服务读入的材料",
                "sources_chars": sum(int(s.get("chars", 0) or 0) for s in ctx["sources"]),
                "claims_chars": len(canonical_json(claims)),
            },
        },
        "chars": packed_chars,
        "tokens": C.TOKEN_UNKNOWN,
        "token_note": C.TOKEN_NOTE,
        "estimated_tokens_range": _estimated_tokens(packed_chars),
        "measured_tokens": (int(measured_tokens["tokens"]) if (measured_tokens and measured_tokens.get("measured")) else C.TOKEN_UNKNOWN),
        "measured_tokens_detail": measured_tokens if (measured_tokens and measured_tokens.get("measured")) else None,
        "measured_tokens_note": ("来自调用方计量" if measured_tokens and measured_tokens.get("measured")
                                 else "没有真实计量：仅显示字符与粗估区间"),
        "claims_used": [c["claim_id"] for c in ctx["packed_claims"]],
        "class_counts": _class_counts(ctx["packed_claims"]),
        "generated_at": now_iso(),
    }
    return pack


def _class_counts(rows: Iterable[dict]) -> dict:
    out: dict[str, int] = {}
    for row in rows:
        out[row.get("class") or "UNKNOWN"] = out.get(row.get("class") or "UNKNOWN", 0) + 1
    return out


def _select_claims(ctx: dict, limit: int) -> list[dict]:
    rows = [c for c in ctx["claims"] if c.get("status") == C.ACTIVE
            and not c.get("subject", "").startswith(("path.", "session.", "constraint."))]
    rows.sort(key=lambda r: (-_score(r, ctx["query"], ctx["kind"]), r["subject"], r["claim_id"]))
    return rows[:limit]


def explain(pack: dict) -> str:
    sizes = pack.get("sizes") or {}
    lines = [
        f"pack {pack.get('pack_id')} · kind={pack.get('kind')} · mode={pack.get('mode')}",
        f"字符：packed {sizes.get('packed_chars')} / raw {sizes.get('raw_chars')} "
        f"(ratio {sizes.get('ratio')})",
        f"Token：实际 {pack.get('tokens')}；粗估区间 {pack.get('estimated_tokens_range', {}).get('low')}"
        f"–{pack.get('estimated_tokens_range', {}).get('high')}（{C.EST_BAND_LABEL}）",
        "sections：" + ", ".join(f"{s['name']}({s['chars']})" for s in pack.get("sections", [])),
    ]
    if pack.get("dropped"):
        lines.append("dropped：" + ", ".join(pack["dropped"]))
    return "\n".join(lines)
