"""Model-switch handoff and session-resume packs.

A handoff pack is a self-contained brief: identity + goal + state + key files
with hashes + open issues + next steps + constraints + verification commands.
A new agent (or a different model) can pick it up without any chat history.

`verify()` re-opens the project and checks that every referenced path still
exists with the recorded hash, so the pack cannot silently go stale.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from . import config as C
from . import context, redact, tokens
from .util import (now_iso, sha256_file, short_sha, truncate)


def _key_files(memory: dict, index: dict, limit: int = 24) -> list[dict]:
    allowed = C.KIND_PATH_FILTER["handoff"]
    files = [p for p in (memory.get("key_paths") or []) if p.get("kind") in allowed]
    files.sort(key=lambda p: (C.PATH_KIND_ORDER.get(p.get("kind"), 9), p.get("path", "")))
    out = []
    for path in files[:limit]:
        out.append({
            "path": path.get("path"),
            "kind": path.get("kind"),
            "sha256": path.get("sha256", ""),
            "short": path.get("short") or short_sha(path.get("sha256", "")),
            "note": truncate(path.get("note", ""), 120),
        })
    return out


def _interrupted(tasks: list[dict]) -> dict:
    pending = [t for t in tasks if t.get("status") in ("RUNNING", "IN_PROGRESS", "PENDING")
               or (t.get("status") == "COMPLETED" and not t.get("finished_at"))]
    if not pending:
        return {"interrupted": False, "count": 0, "tasks": []}
    return {
        "interrupted": True,
        "count": len(pending),
        "tasks": [{"task_id": t.get("task_id"), "title": t.get("title"), "status": t.get("status")}
                  for t in pending[-3:]],
        "note": "检测到未收尾任务；恢复时先确认其产物是否已写入，再决定重跑或补记录",
    }


SIZE_MARK = "@@SIZE@@"


def _finalize(text: str) -> tuple[str, int]:
    """Replace the size marker with the true final character count (converges)."""
    size = len(text)
    for _ in range(4):
        final = text.replace(SIZE_MARK, str(size))
        if len(final) == size:
            return final, size
        size = len(final)
    return text.replace(SIZE_MARK, str(size)), size


def build(project: dict, memory: dict, index: dict, store: Any, *, to_model: str,
          from_model: str = "UNKNOWN", budget_chars: int = C.DEFAULT_BUDGET_CHARS,
          measured_tokens: dict | None = None, tasks: list[dict] | None = None) -> dict:
    tasks = tasks if tasks is not None else store.tasks()
    core = context.build(
        memory, index, project,
        kind="handoff",
        task_text=f"把当前项目交接给 {to_model}：按本包继续，不重读历史",
        budget_chars=budget_chars,
        measured_tokens=measured_tokens,
        tasks=tasks,
    )
    files = _key_files(memory, index)
    resume = _interrupted(tasks)
    last_task = (memory.get("tasks_recent") or [{}])[-1]

    lines: list[str] = []
    lines.append(f"# 交接包 HANDOFF · {project.get('name')}")
    lines.append("")
    lines.append(f"- 项目根: `{project.get('root')}`")
    lines.append(f"- 项目键: `{project.get('key')}`  ·  记忆 rev: {memory.get('revision')}  ·  索引 rev: {index.get('revision')}")
    lines.append(f"- 换手: {from_model} → {to_model}  ·  生成: {now_iso()}")
    lines.append(f"- 体积: {SIZE_MARK} / {core['sizes']['raw_chars']} 字符（raw 为完整历史口径）  ·  tokens: {C.TOKEN_UNKNOWN}")
    lines.append("")
    lines.append("## 0. 接手规则（硬性）")
    lines.append("1. 先读完本包，再动手；不要要求重发聊天历史。")
    lines.append("2. 需要源码/测试原文时，按下方「路径 + sha」直接打开；sha 不符说明文件已被改动，先查明原因。")
    lines.append("3. 按「下一步」顺序执行，先解决「未解决问题」，不要回退「架构决策」。")
    lines.append("4. 完成后调用 `memory task` 登记：改了哪些文件、做了什么决策、开了/关了哪些问题、新的下一步。")
    lines.append("5. 不修改冻结发布目录，不把任何令牌/Cookie/密钥/个人信息写进上下文。")
    lines.append("")
    lines.append(f"## 1. 当前目标（v{memory.get('goal', {}).get('version', 1)}）")
    lines.append(truncate(memory.get("goal", {}).get("text", ""), 1500) or "（未写入目标）")
    changes = memory.get("requirement_changes") or []
    if changes:
        lines.append("")
        lines.append("需求变更记录:")
        for c in changes[-3:]:
            lines.append(f"- v{c.get('from_version')}→v{c.get('to_version')} by {c.get('task_id')}: {c.get('summary')}")
    lines.append("")
    progress = memory.get("progress", {})
    lines.append("## 2. 进度快照")
    lines.append(f"- 阶段: {progress.get('phase')}  ·  进度: {progress.get('percent')}%  ·  "
                 f"完成任务 {progress.get('tasks_completed')} / 失败 {progress.get('tasks_failed')}")
    if last_task:
        lines.append(f"- 最近任务: {last_task.get('task_id')} [{last_task.get('status')}] {last_task.get('title')} "
                     f"(model={last_task.get('model')})")
        if last_task.get("summary"):
            lines.append(f"- 最近总结: {last_task['summary']}")
    if resume["interrupted"]:
        lines.append(f"- ⚠ 中断: {resume['count']} 个任务未收尾 → {resume['note']}")

    lines.append("")
    lines.append("## 3. 关键文件（路径 + sha，直接打开这些）")
    if files:
        for f in files:
            lines.append(f"- `{f['path']}` [{f['kind']}] sha={f['short']}" + (f" — {f['note']}" if f["note"] else ""))
    else:
        lines.append("- （索引为空：先运行 `index`）")

    lines.append("")
    lines.append("## 4. 未解决问题（优先）")
    issues = memory.get("issues_open") or []
    if issues:
        for issue in issues[:8]:
            lines.append(f"- {issue.get('id')} [{issue.get('severity')}] {issue.get('title')} — "
                         f"{truncate(issue.get('detail',''), 200)} (来源 {issue.get('task_id')})")
    else:
        lines.append("- 无")

    lines.append("")
    lines.append("## 5. 下一步（按优先级）")
    steps = memory.get("next_steps") or []
    if steps:
        for step in steps[:8]:
            extra = f" · 完成条件: {step['done_when']}" if step.get("done_when") else ""
            lines.append(f"- {step.get('id')} [{step.get('priority')}] {step.get('text')}{extra}")
    else:
        lines.append("- 无登记；先补计划（memory edit/add_next_step）")

    lines.append("")
    lines.append("## 6. 架构决策（不要回退）")
    decisions = [d for d in (memory.get("decisions") or []) if d.get("status") == "ACTIVE"]
    if decisions:
        for dec in decisions[-10:]:
            lines.append(f"- {dec.get('id')} {dec.get('title')} — {truncate(dec.get('rationale',''), 180)}")
    else:
        lines.append("- 无")

    lines.append("")
    lines.append("## 7. 约束与禁止")
    for con in (memory.get("constraints") or [])[:8]:
        lines.append(f"- [{con.get('id')}] {con.get('text')}")

    lines.append("")
    lines.append("## 8. 最近变更")
    for task in (memory.get("tasks_recent") or [])[-5:]:
        lines.append(f"- {task.get('task_id')} {task.get('title')} [{task.get('status')}] → "
                     f"{', '.join(task.get('files_changed') or []) or '（无文件）'}")

    lines.append("")
    lines.append("## 9. 验证命令")
    commands = memory.get("verify_commands") or []
    if commands:
        for cmd in commands[:5]:
            lines.append(f"- `{cmd}`")
    else:
        lines.append("- 未登记")

    lines.append("")
    lines.append("## 10. 证据引用（任务 ID + 路径 + 哈希）")
    evs = core.get("evidence") or []
    if evs:
        for ev in evs[:8]:
            lines.append(f"- {ev.get('task_id')} · `{ev.get('path')}` · sha={short_sha(ev.get('sha256','')) or '—'}")
    else:
        lines.append("- 无")

    lines.append("")
    lines.append("## 11. 恢复检查清单")
    lines.append("1. `memory verify` 校验本包所有路径/哈希 → 应全部 ok。")
    lines.append("2. `memory context --kind resume` 取恢复包，确认未收尾任务。")
    lines.append("3. 打开第 3 节前两个文件，确认内容与 sha 一致。")
    lines.append("4. 从第 5 节第一条开始，完成后登记任务。")

    text = "\n".join(lines) + "\n"
    text, _ = _finalize(text)
    packed = tokens.text_size(text)
    pack = {
        "schema": C.SCHEMA_HANDOFF,
        "type": "handoff",
        "pack_id": core["pack_id"],
        "project": {"key": project.get("key"), "name": project.get("name"), "root": project.get("root")},
        "from_model": from_model,
        "to_model": to_model,
        "memory_revision": int(memory.get("revision", 0) or 0),
        "index_revision": int(index.get("revision", 0) or 0),
        "goal": {"version": memory.get("goal", {}).get("version"), "text": memory.get("goal", {}).get("text", "")},
        "progress": dict(memory.get("progress") or {}),
        "key_files": files,
        "open_issues": [{"id": i.get("id"), "title": i.get("title"), "detail": i.get("detail")}
                        for i in (memory.get("issues_open") or [])[:8]],
        "next_steps": [{"id": s.get("id"), "priority": s.get("priority"), "text": s.get("text"),
                        "done_when": s.get("done_when")} for s in (memory.get("next_steps") or [])[:8]],
        "constraints": [c.get("text") for c in (memory.get("constraints") or [])[:8]],
        "decisions": [{"id": d.get("id"), "title": d.get("title")} for d in decisions[-10:]],
        "run_commands": list(memory.get("verify_commands") or [])[:5],
        "evidence": evs[:8],
        "resume": resume,
        "text": text,
        "core_context": {"sections": core.get("sections"), "dropped": core.get("dropped")},
        "sizes": {
            "packed_chars": packed["chars"],
            "packed_bytes": packed["bytes"],
            "raw_chars": core["sizes"]["raw_chars"],
            "ratio": tokens.compact_ratio(packed["chars"], core["sizes"]["raw_chars"]),
            "basis": core["sizes"]["basis"],
        },
        "tokens": C.TOKEN_UNKNOWN,
        "token_note": C.TOKEN_NOTE,
        "generated_at": now_iso(),
    }
    tokens.apply(pack, measured_tokens)
    return pack


def build_resume(project: dict, memory: dict, index: dict, store: Any, *, model: str = "UNKNOWN",
                 budget_chars: int = C.DEFAULT_BUDGET_CHARS, measured_tokens: dict | None = None) -> dict:
    tasks = store.tasks()
    resume = _interrupted(tasks)
    last_task = (memory.get("tasks_recent") or [{}])[-1]
    key_files = _key_files(memory, index)
    lines = [f"# 会话恢复包 · {project.get('name')}", ""]
    lines.append(f"- 项目根: `{project.get('root')}`")
    lines.append(f"- 记忆 rev {memory.get('revision')} / 索引 rev {index.get('revision')} · 恢复模型: {model}")
    lines.append("")
    lines.append("## 从哪里继续")
    if resume["interrupted"]:
        lines.append(f"- ⚠ {resume['count']} 个任务未收尾: " +
                     ", ".join(f"{t['task_id']}({t['status']})" for t in resume["tasks"]))
        lines.append("- 先核对产物是否已落盘；已落盘则补登记，未落盘则重跑该任务。")
    else:
        lines.append("- 上次任务均已收尾；按下一步继续。")
    if last_task.get("task_id"):
        lines.append(f"- 最近任务: {last_task.get('task_id')} [{last_task.get('status')}] "
                     f"{last_task.get('title')} (model={last_task.get('model')})")
    lines.append("")
    lines.append(f"## 目标（v{memory.get('goal', {}).get('version', 1)}）")
    lines.append(truncate(memory.get("goal", {}).get("text", ""), 900) or "（未写入目标）")
    lines.append("")
    lines.append("## 关键文件（路径 + sha）")
    for f in key_files[:12]:
        lines.append(f"- `{f['path']}` [{f['kind']}] sha={f['short']}")
    lines.append("")
    lines.append("## 恢复后第一步")
    steps = memory.get("next_steps") or []
    if steps:
        for step in steps[:4]:
            lines.append(f"- {step.get('id')} [{step.get('priority')}] {step.get('text')}")
    else:
        lines.append("- 无登记下一步；先与用户确认目标。")
    lines.append("")
    lines.append("## 上下文（精简）")
    prefix = "\n".join(lines) + "\n"

    # the pack budget covers the whole resume document, not only the inner core
    core_budget = max(C.MIN_BUDGET_CHARS, int(budget_chars) - len(prefix) - 40)
    core = context.build(
        memory, index, project,
        kind="resume",
        task_text="会话恢复：从中断处继续，不要重发历史",
        budget_chars=core_budget,
        measured_tokens=measured_tokens,
        tasks=tasks,
    )
    text = prefix + core["text"]
    packed = tokens.text_size(text)
    pack = {
        "schema": C.SCHEMA_HANDOFF,
        "type": "resume",
        "pack_id": core["pack_id"],
        "project": {"key": project.get("key"), "name": project.get("name"), "root": project.get("root")},
        "memory_revision": int(memory.get("revision", 0) or 0),
        "index_revision": int(index.get("revision", 0) or 0),
        "goal": {"version": memory.get("goal", {}).get("version"), "text": memory.get("goal", {}).get("text", "")},
        "resume": resume,
        "last_task": last_task,
        "key_files": key_files,
        "run_commands": list(memory.get("verify_commands") or [])[:5],
        "next_steps": [{"id": s.get("id"), "priority": s.get("priority"), "text": s.get("text")}
                       for s in (memory.get("next_steps") or [])[:6]],
        "text": text,
        "sizes": {
            "packed_chars": packed["chars"],
            "packed_bytes": packed["bytes"],
            "raw_chars": core["sizes"]["raw_chars"],
            "ratio": tokens.compact_ratio(packed["chars"], core["sizes"]["raw_chars"]),
            "basis": core["sizes"]["basis"],
        },
        "tokens": C.TOKEN_UNKNOWN,
        "token_note": C.TOKEN_NOTE,
        "generated_at": now_iso(),
    }
    tokens.apply(pack, measured_tokens)
    return pack


# --------------------------------------------------------------------------- verify
def verify(pack: dict, root: str | Path, store: Any = None) -> dict:
    root = Path(root)
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    if store is not None:
        add("project_key", pack.get("project", {}).get("key") == store.key,
            f"pack={pack.get('project', {}).get('key')} store={store.key}")

    for f in pack.get("key_files") or []:
        path = root / f["path"]
        if not path.exists():
            add(f"path:{f['path']}", False, "missing")
            continue
        actual = sha256_file(path)
        ok = actual.startswith(f["sha256"][:12]) if f.get("sha256") else True
        add(f"path:{f['path']}", ok, f"sha {short_sha(actual)} vs {f.get('short')}")

    if store is not None:
        memory = store.load_memory() or {}
        add("memory_revision_current", int(memory.get("revision", 0) or 0) == int(pack.get("memory_revision", 0) or 0),
            f"pack={pack.get('memory_revision')} store={memory.get('revision')}")
        mem_ids = [i.get("id") for i in (memory.get("issues_open") or [])]
        pack_ids = [i.get("id") for i in (pack.get("open_issues") or [])]
        add("open_issues_consistent", set(pack_ids) <= set(mem_ids),
            f"pack={len(pack_ids)} memory={len(mem_ids)}")
        mem_steps = [s.get("text") for s in (memory.get("next_steps") or [])]
        pack_steps = [s.get("text") for s in (pack.get("next_steps") or [])]
        add("next_steps_consistent", set(pack_steps) <= set(mem_steps),
            f"pack={len(pack_steps)} memory={len(mem_steps)}")
    add("next_steps", bool(pack.get("next_steps")),
        f"{len(pack.get('next_steps') or [])} steps")
    add("run_commands", bool(pack.get("run_commands")), f"{len(pack.get('run_commands') or [])} commands")
    add("goal", bool(pack.get("goal", {}).get("text")), "goal present" if pack.get("goal") else "missing goal")

    passed = sum(1 for c in checks if c["ok"])
    return {
        "ok": passed == len(checks),
        "score": round(passed / max(1, len(checks)), 3),
        "passed": passed,
        "total": len(checks),
        "checks": checks,
        "verified_at": now_iso(),
    }


def write(pack: dict, out_dir: str | Path, name: str | None = None) -> dict:
    from .util import atomic_write_json, atomic_write_text

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stem = name or ("HANDOFF" if pack.get("type") == "handoff" else "RESUME")
    md_path = out / f"{stem}.md"
    json_path = out / f"{stem}.json"
    atomic_write_text(md_path, pack.get("text", ""))
    atomic_write_json(json_path, pack)
    return {"markdown": str(md_path), "json": str(json_path)}
