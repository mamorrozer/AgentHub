"""Minimal-necessary-context packer.

A pack is built for one task kind, under a character budget, from memory + the
project index.  It never dumps the project: it packs goal, state, open issues,
next steps, key paths, decisions and a handful of digests, each with path + hash
so a reader can open the original evidence on demand.

Accounting is explicit: `raw_chars` is what a "full history" baseline would have
cost, `packed_chars` is what this pack costs, and Tokens stay UNKNOWN unless a
measurement is supplied.
"""
from __future__ import annotations

import json
from typing import Any

from . import config as C
from . import model, redact, tokens
from .util import (canonical_json, now_iso, pretty_json, short_sha, tokens as tok, truncate)

SECTION_TITLES = {
    "task": "当前任务",
    "goal": "当前目标",
    "state": "开发进度",
    "constraints": "硬约束（不可越过）",
    "open_issues": "未解决问题",
    "next_steps": "下一步",
    "key_paths": "关键路径（路径+哈希，按需打开）",
    "decisions": "架构决策",
    "recent_changes": "最近变更",
    "file_digests": "相关文件摘要",
    "verify": "验证方式",
    "evidence": "证据引用",
    "snippets": "文件片段（按需，已脱敏）",
}


def normalize_kind(kind: str) -> str:
    low = (kind or "").strip().lower()
    low = C.KIND_ALIASES.get(low, low)
    return low if low in C.KIND_PROFILES else C.DEFAULT_PROFILE


def _profile(kind: str) -> list[str]:
    return C.KIND_PROFILES[normalize_kind(kind)]


def _section_task(memory: dict, ctx: dict) -> str:
    kind = ctx["kind"]
    lines = [f"任务类型: {kind}"]
    if ctx.get("task_text"):
        lines.append(ctx["task_text"].strip())
    elif ctx.get("question"):
        lines.append(f"问题: {ctx['question'].strip()}")
    else:
        top = (memory.get("next_steps") or [{}])[0]
        lines.append("（未显式给出任务；按最高优先级下一步执行）")
        if top.get("text"):
            lines.append(f"建议任务: {top['text']}")
    if ctx.get("focus_paths"):
        lines.append("重点关注: " + ", ".join(ctx["focus_paths"][:8]))
    return "\n".join(lines)


def _section_goal(memory: dict, ctx: dict) -> str:
    goal = memory.get("goal") or {}
    text = truncate(goal.get("text") or "（尚未写入目标）", 1200)
    lines = [f"版本 v{goal.get('version', 1)}（{goal.get('changed_at', '')}）", text]
    history = goal.get("history") or []
    if history:
        last = history[-1]
        lines.append(f"上一版本 v{last.get('version')}: {truncate(last.get('text', ''), 200)}")
    changes = memory.get("requirement_changes") or []
    if changes:
        c = changes[-1]
        lines.append(f"最近需求变更: v{c.get('from_version')}→v{c.get('to_version')} by {c.get('task_id')} — {c.get('summary', '')}")
    return "\n".join(lines)


def _section_state(memory: dict, ctx: dict) -> str:
    p = memory.get("progress") or {}
    last = memory.get("last_task") or {}
    lines = [
        f"阶段: {p.get('phase', 'START')}  进度: {p.get('percent', 0)}%  "
        f"已完成任务: {p.get('tasks_completed', 0)}  失败: {p.get('tasks_failed', 0)}",
    ]
    if last:
        lines.append(f"最近任务: {last.get('task_id')} [{last.get('status')}] {last.get('title')}")
    recent = (memory.get("tasks_recent") or [])[-1:]
    for task in recent:
        if task.get("summary"):
            lines.append(f"最近总结: {task['summary']} (model={task.get('model')})")
    if p.get("note"):
        lines.append(f"说明: {p['note']}")
    return "\n".join(lines)


def _section_constraints(memory: dict, ctx: dict) -> str:
    items = memory.get("constraints") or []
    return "\n".join(f"- [{c.get('id')}] {c.get('text')}" for c in items[:8])


def _section_open_issues(memory: dict, ctx: dict) -> str:
    issues = memory.get("issues_open") or []
    if not issues:
        return "- 无未解决问题"
    out = []
    for issue in issues[:6]:
        detail = truncate(issue.get("detail", ""), 180)
        line = f"- {issue.get('id')} [{issue.get('severity')}] {issue.get('title')}"
        if detail:
            line += f" — {detail}"
        line += f" (来源 {issue.get('task_id')})"
        out.append(line)
    if len(issues) > 6:
        out.append(f"- …另有 {len(issues) - 6} 个未解决问题（用 search 查看）")
    return "\n".join(out)


def _section_next_steps(memory: dict, ctx: dict) -> str:
    steps = memory.get("next_steps") or []
    if not steps:
        return "- 无登记下一步；先补计划再执行"
    out = []
    for step in steps[:6]:
        line = f"- {step.get('id')} [{step.get('priority')}] {step.get('text')}"
        if step.get("done_when"):
            line += f"（完成条件: {step['done_when']}）"
        out.append(line)
    return "\n".join(out)


def _section_key_paths(memory: dict, ctx: dict) -> str:
    allowed = C.KIND_PATH_FILTER.get(ctx["kind"], ())
    entries = []
    query = tok(ctx.get("question", "") + " " + ctx.get("task_text", ""))
    focus = {p.lower() for p in (ctx.get("focus_paths") or [])}
    for path in memory.get("key_paths") or []:
        if allowed and path.get("kind") not in allowed:
            continue
        score = 0
        if path.get("path", "").lower() in focus:
            score += 100
        score += len(query & tok(path.get("path", "") + " " + path.get("note", "")))
        entries.append((score, path))
    entries.sort(key=lambda item: (-item[0], C.PATH_KIND_ORDER.get(item[1].get("kind"), 9), item[1].get("path", "")))
    if not entries:
        return "- 尚未登记关键路径；先运行 index 或完成一个任务"
    out = []
    for _, path in entries[:18]:
        note = truncate(path.get("note", ""), 90)
        line = f"- {path.get('path')} [{path.get('kind')}] sha={path.get('short', short_sha(path.get('sha256', '')))}"
        if note:
            line += f" — {note}"
        out.append(line)
    if len(entries) > 18:
        out.append(f"- …另有 {len(entries) - 18} 条，用 search 精确定位")
    return "\n".join(out)


def _section_decisions(memory: dict, ctx: dict) -> str:
    decisions = [d for d in (memory.get("decisions") or []) if d.get("status") == "ACTIVE"]
    if not decisions:
        return "- 尚无架构决策记录"
    out = []
    for dec in decisions[-6:]:
        line = f"- {dec.get('id')} {dec.get('title')}"
        if dec.get("rationale"):
            line += f" — {truncate(dec['rationale'], 160)}"
        out.append(line)
    return "\n".join(out)


def _section_recent_changes(memory: dict, ctx: dict) -> str:
    tasks = (memory.get("tasks_recent") or [])[-5:]
    out = []
    for task in tasks:
        files = ", ".join(task.get("files_changed") or []) or "（未记录文件）"
        out.append(f"- {task.get('task_id')} {task.get('title')} [{task.get('status')}] → {files}")
    delta = ctx.get("index_delta") or {}
    changed = list(delta.get("changed") or []) + list(delta.get("added") or [])
    if changed:
        out.append("- 最近索引变更: " + ", ".join(changed[:8]))
    return "\n".join(out) or "- 无变更记录"


def _select_digest_files(ctx: dict, limit: int) -> list[dict]:
    entries = ctx.get("index_entries") or []
    allowed = C.KIND_PATH_FILTER.get(ctx["kind"], ())
    query = tok(ctx.get("question", "") + " " + ctx.get("task_text", ""))
    focus = {p.lower() for p in (ctx.get("focus_paths") or [])}
    scored = []
    for entry in entries:
        if entry.get("kind") in ("secret",):
            continue
        if allowed and entry.get("kind") not in allowed:
            continue
        path = entry.get("path", "")
        score = 100 - C.PATH_KIND_ORDER.get(entry.get("kind"), 9) * 10
        if path.lower() in focus:
            score += 200
        score += 12 * len(query & tok(path))
        score += 6 * len(query & tok(entry.get("digest", "")))
        if entry.get("kind") == "artifact":
            score -= 30
        scored.append((score, path, entry))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [entry for _, _, entry in scored[:limit]]


def _section_file_digests(memory: dict, ctx: dict) -> str:
    limit = 8 if ctx["kind"] in ("handoff", "resume", "review") else 6
    selected = _select_digest_files(ctx, limit)
    if not selected:
        return "- 无相关文件摘要"
    out = []
    for entry in selected:
        digest = truncate(entry.get("digest", ""), 220)
        out.append(f"- {entry.get('path')} [{entry.get('kind')}] sha={short_sha(entry.get('sha256', ''))}: {digest}")
        redact.merge_counts(ctx["redactions"], entry.get("redaction") or {})
    return "\n".join(out)


def _section_verify(memory: dict, ctx: dict) -> str:
    commands = memory.get("verify_commands") or []
    if not commands:
        commands = []
        kinds = {e.get("kind") for e in (ctx.get("index_entries") or [])}
        if "test" in kinds:
            commands.append("python -X utf8 -m unittest discover -s tests -v")
    if not commands:
        return "- 未登记验证命令；完成任务时请附带 tests.command"
    return "\n".join(f"- `{c}`" for c in commands[:5])


def _section_evidence(memory: dict, ctx: dict) -> str:
    refs = ctx.get("evidence") or []
    if not refs:
        tasks = memory.get("tasks_recent") or []
        refs = [{"task_id": t.get("task_id"), "path": (t.get("files_changed") or ["(none)"])[0],
                 "sha256": "", "note": t.get("title", "")} for t in tasks[-5:]]
    out = []
    for ref in refs[:8]:
        sha = short_sha(ref.get("sha256", "")) if ref.get("sha256") else "—"
        out.append(f"- {ref.get('task_id') or 'TASK'} · {ref.get('path')} · sha={sha}"
                   + (f" · {truncate(ref.get('note',''), 80)}" if ref.get("note") else ""))
    out.append("（以上路径+哈希可直接复核，无需重新读全文）")
    return "\n".join(out)


def _section_snippets(memory: dict, ctx: dict) -> str:
    count = int(ctx.get("snippets") or 0)
    if count <= 0:
        return ""
    selected = _select_digest_files(ctx, count)
    out = []
    root = ctx.get("root")
    from pathlib import Path

    for entry in selected:
        path = Path(root) / entry.get("path", "")
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = raw.splitlines()[: C.MAX_SNIPPET_LINES]
        body, counts = redact.scan("\n".join(lines))
        total = len(raw.splitlines())
        header = f"### {entry.get('path')} (前 {len(lines)}/{total} 行, sha={short_sha(entry.get('sha256',''))})"
        out.append(header + "\n```\n" + body + "\n```")
        redact.merge_counts(ctx.setdefault("redactions", {}), counts)
    return "\n\n".join(out)


BUILDERS = {
    "task": _section_task,
    "goal": _section_goal,
    "state": _section_state,
    "constraints": _section_constraints,
    "open_issues": _section_open_issues,
    "next_steps": _section_next_steps,
    "key_paths": _section_key_paths,
    "decisions": _section_decisions,
    "recent_changes": _section_recent_changes,
    "file_digests": _section_file_digests,
    "verify": _section_verify,
    "evidence": _section_evidence,
    "snippets": _section_snippets,
}


def build(memory: dict, index: dict, project: dict, *, kind: str = "plan",
          question: str = "", task_text: str = "", budget_chars: int = C.DEFAULT_BUDGET_CHARS,
          include_file_snippets: int = 0, focus_paths: list[str] | None = None,
          measured_tokens: dict | None = None, index_delta: dict | None = None,
          tasks: list[dict] | None = None) -> dict:
    kind = normalize_kind(kind)
    ctx = {
        "kind": kind,
        "question": question or "",
        "task_text": task_text or "",
        "focus_paths": list(focus_paths or []),
        "index_entries": index.get("entries") or [],
        "root": project.get("root"),
        "index_delta": index_delta or {},
        "redactions": {},
        "snippets": include_file_snippets,
        "evidence": [],
    }
    budget = max(C.MIN_BUDGET_CHARS, min(C.MAX_BUDGET_CHARS, int(budget_chars or C.DEFAULT_BUDGET_CHARS)))

    # evidence refs are collected before rendering so the section can reference them
    task_rows = tasks if tasks is not None else []
    for row in task_rows[-6:]:
        for ev in row.get("evidence") or []:
            ctx["evidence"].append({"task_id": row.get("task_id"), "path": ev.get("path"),
                                    "sha256": ev.get("sha256", ""), "note": ev.get("note", "")})

    header = (
        f"# AgentHub 项目上下文包 · {project.get('name')}\n"
        f"kind={kind} · memory_rev={memory.get('revision')} · index_rev={index.get('revision')} · "
        f"budget={budget} chars\n"
        f"读取规则: 先看本包结论；需要原文时按「路径+sha」打开，不要重读历史。\n"
    )
    sections: list[dict] = []
    dropped: list[str] = []
    parts = [header]
    used = len(header)
    truncated_any = False

    for name in _profile(kind):
        builder = BUILDERS.get(name)
        if not builder:
            continue
        body = builder(memory, ctx).strip()
        if not body:
            continue
        # Redact at render time as well: memory text (task summaries, decisions,
        # issues) is model-written and may contain a key or an address.
        body, counts = redact.scan(body)
        redact.merge_counts(ctx["redactions"], counts)
        title = SECTION_TITLES.get(name, name)
        block_head = f"\n## {title}\n"
        room = budget - used - len(block_head) - 2
        if room < 60:
            dropped.append(name)
            continue
        was_truncated = False
        if len(body) > room:
            body = truncate(body, room, f" …[省略 {len(body) - room} 字符]")
            was_truncated = True
            truncated_any = True
        block = block_head + body + "\n"
        parts.append(block)
        used += len(block)
        sections.append({"name": name, "title": title, "chars": len(block), "truncated": was_truncated})

    text = "".join(parts)
    packed = tokens.text_size(text)

    memory_text = pretty_json(memory)
    task_text_all = "\n".join(canonical_json(t) for t in task_rows)
    index_text = "\n".join(f"{e.get('path')}|{e.get('digest','')}" for e in (index.get("entries") or []))
    source_chars = int((index.get("totals") or {}).get("bytes", 0) or 0)
    raw_chars = len(memory_text) + len(task_text_all) + len(index_text)

    evidence_paths = [e for e in ctx["evidence"] if e.get("path")]
    pack = {
        "schema": C.SCHEMA_CONTEXT,
        "pack_id": "",
        "project": {"key": project.get("key"), "name": project.get("name"), "root": project.get("root")},
        "kind": kind,
        "question": question or "",
        "task_text": task_text or "",
        "budget_chars": budget,
        "text": text,
        "sections": sections,
        "dropped": dropped,
        "truncated": truncated_any,
        "memory_revision": int(memory.get("revision", 0) or 0),
        "index_revision": int(index.get("revision", 0) or 0),
        "sizes": {
            "raw_chars": raw_chars,
            "packed_chars": packed["chars"],
            "packed_bytes": packed["bytes"],
            "ratio": tokens.compact_ratio(packed["chars"], raw_chars),
            "basis": {
                "memory_chars": len(memory_text),
                "tasks_chars": len(task_text_all),
                "index_chars": len(index_text),
                "source_file_chars": source_chars,
                "definition": "raw = memory.json + 全部任务记录 + 全部索引摘要；source_file_chars 仅作参考，不计入比值",
            },
        },
        "tokens": C.TOKEN_UNKNOWN,
        "token_note": C.TOKEN_NOTE,
        "evidence": evidence_paths[:10],
        "redaction": redact.summary(ctx["redactions"]),
        "focus_paths": list(focus_paths or []),
        "generated_at": now_iso(),
    }
    from .util import sha256_text

    seed = (f"{project.get('key')}|{kind}|{question}|{task_text}|{memory.get('revision')}|"
            f"{index.get('revision')}|{budget}|{include_file_snippets}")
    pack["pack_id"] = sha256_text(seed)[:16]
    tokens.apply(pack, measured_tokens)
    return pack


def render_markdown(pack: dict) -> str:
    return pack.get("text", "")


def explain(pack: dict) -> str:
    """Human-readable accounting: what was packed, what was left out."""
    s = pack.get("sizes") or {}
    lines = [
        f"pack {pack.get('pack_id')} kind={pack.get('kind')}",
        f"packed {s.get('packed_chars')} chars / raw {s.get('raw_chars')} chars "
        f"ratio={s.get('ratio')} tokens={pack.get('tokens')}",
        "sections: " + ", ".join(f"{x['name']}({x['chars']})" for x in pack.get("sections", [])),
    ]
    if pack.get("dropped"):
        lines.append("dropped: " + ", ".join(pack["dropped"]))
    if pack.get("redaction", {}).get("count"):
        lines.append(f"redacted: {pack['redaction']['count']} matches {pack['redaction']['rules']}")
    return "\n".join(lines)
