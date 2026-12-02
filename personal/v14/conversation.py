"""AgentHub V1.4 · 对话式项目入口。

用户只说一句话，本模块负责把它落到一个真实的 AgentHub 项目上：

    自然语言目标(+附件/约束/模式) → 选或建工程 → 计划草稿 → 审阅/修改
    → 应用为任务 DAG（core.configure_steps） → 交给 adaptive 执行

边界：
  * 计划草稿先落在 `.agenthub_personal/plan/draft.json`，**不自动执行**；
    只有显式 `apply` 才会改写任务 DAG。
  * 任务状态仍只有 `state.json` 一处；草稿不是第二套状态。
  * 修改计划既支持自然语言指令，也支持面板/CLI 直接改草稿结构化字段。
"""

from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from personal import core, runtime as _runtime
from personal.v14 import memory, modes, planner, sessions

SCHEMA = "agenthub.v14.conversation/1"
STATE_NAME = ".agenthub_personal"
WORKSPACE = Path(__file__).resolve().parents[2]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _project_dir(project) -> Path:
    """Resolve relative project ids from the configured data root."""
    path = Path(str(project))
    if path.is_absolute():
        return path.resolve()
    for base in (_runtime.data_root(), Path.cwd()):
        candidate = base / path
        if candidate.exists():
            return candidate.resolve()
    return (_runtime.data_root() / path).resolve()


def draft_path(project) -> Path:
    return _project_dir(project) / STATE_NAME / "plan" / "draft.json"


def load_draft(project) -> dict:
    path = draft_path(project)
    if not path.is_file():
        raise FileNotFoundError("该项目还没有计划草稿，请先对话生成计划")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save_draft(project, draft: dict) -> dict:
    path = draft_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    draft["updated_at"] = _now()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(draft, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(path))
    return draft


# --------------------------------------------------------------------------
# 工程选择 / 创建 / 导入
# --------------------------------------------------------------------------
def slug_from(text: str, limit: int = 24) -> str:
    cleaned = re.sub(r"[\\/:*?\"<>|\r\n]+", "", str(text or "")).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = re.sub(r"[^\w\u4e00-\u9fff\-]+", "", cleaned)
    cleaned = cleaned.strip("._-")
    if not cleaned:
        return "proj_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    return cleaned[:limit]


def resolve_project(project, goal_text: str = "", display_name: str = "") -> dict:
    """返回 {project, created, imported}；不存在就建，存在但不是 AgentHub 工程就导入。"""
    from personal.v14 import projects as projects_v14  # 延迟导入，避免循环

    if not project:
        name = slug_from(display_name or goal_text)
        root = _runtime.projects_root() / name
        if root.exists():
            name = name + "_" + datetime.now().strftime("%H%M%S")
            root = _runtime.projects_root() / name
        info = projects_v14.create(display_name or goal_text.strip()[:40] or name,
                                   goal_text.strip(), folder=name)
        return {"project": info["abs_path"], "created": True, "imported": False,
                "path": info["path"], "display_name": info["display_name"]}

    path = Path(project).expanduser()
    if not path.is_absolute():
        path = _runtime.resolve(path)
    path = path.resolve()
    if (path / STATE_NAME / "state.json").is_file():
        return {"project": path, "created": False, "imported": False,
                "path": rec_rel(path), "display_name": ""}
    if path.is_dir():
        info = projects_v14.import_external(path, display_name=display_name or path.name,
                                            goal=goal_text or None)
        return {"project": Path(info["abs_path"]), "created": False, "imported": True,
                "path": info["path"], "display_name": info["display_name"]}
    raise FileNotFoundError("找不到工程目录: %s" % path)


def rec_rel(path: Path) -> str:
    try:
        return _runtime.rel_to_data(path)
    except ValueError:
        return str(Path(path).resolve())


# --------------------------------------------------------------------------
# 附件与约束
# --------------------------------------------------------------------------
_ATTACH_MAX_BYTES = 40 * 1024 * 1024
_ATTACH_MAX_COUNT = 20


def ingest_attachments(project, paths) -> list[dict]:
    project = _project_dir(project)
    target_dir = project / "inputs" / "attachments"
    items = []
    for raw in list(paths or [])[:_ATTACH_MAX_COUNT]:
        value = str(raw or "").strip().strip('"')
        if not value:
            continue
        src = Path(value).expanduser()
        if not src.is_file():
            items.append({"path": value, "status": "MISSING"})
            continue
        if src.stat().st_size > _ATTACH_MAX_BYTES:
            items.append({"path": value, "status": "TOO_LARGE",
                          "bytes": src.stat().st_size})
            continue
        target_dir.mkdir(parents=True, exist_ok=True)
        name = src.name
        dest = target_dir / name
        if dest.exists():
            dest = target_dir / ("%s_%s%s" % (src.stem, datetime.now().strftime("%H%M%S"), src.suffix))
        shutil.copy2(src, dest)
        digest = core.sha256_file(dest)
        record = {"name": name, "path": str(dest.relative_to(project)).replace(os.sep, "/"),
                  "bytes": dest.stat().st_size, "sha256": digest, "status": "INGESTED",
                  "source": str(src)}
        items.append(record)
        memory.remember(project, "note", "附件已导入：%s" % name,
                        meta={"path": record["path"], "sha256": digest})
    return items


def _write_inputs(project, goal: str, constraints, attachments) -> None:
    project = _project_dir(project)
    (project / "inputs").mkdir(parents=True, exist_ok=True)
    (project / "inputs" / "goal.md").write_text(str(goal).strip() + "\n", encoding="utf-8")
    body = ["# 项目约束", "", "以下约束在所有步骤里都有效。", ""]
    for item in constraints or []:
        body.append("- " + str(item).strip())
    if not constraints:
        body.append("- （未显式声明约束；按目标与验收条件执行）")
    if attachments:
        body += ["", "## 附带材料", ""]
        for item in attachments:
            if item.get("status") == "INGESTED":
                body.append("- `%s` · %s bytes · sha256 `%s`" % (
                    item["path"], item.get("bytes"), item.get("sha256")))
            else:
                body.append("- `%s` · 未导入（%s）" % (item.get("path"), item.get("status")))
    (project / "inputs" / "constraints.md").write_text("\n".join(body) + "\n", encoding="utf-8")


def write_contract(project, goal: str, constraints, steps) -> Path:
    """把目标、约束和任务表写进 inputs/contract.md；所有步骤只读这一个契约。"""
    project = _project_dir(project)
    lines = ["# 项目接口契约", "", "## 项目目标", "", str(goal).strip(), ""]
    if constraints:
        lines += ["## 约束", ""] + ["- " + str(c).strip() for c in constraints] + [""]
    lines += [
        "## 共享执行约定", "",
        "- 每个步骤只读本文件与本步骤输入，不复制完整项目历史。",
        "- 产物必须写到 expected_artifacts 指定路径；缺文件即判失败。",
        "- 测试必须由 Local 真实执行并以退出码为准，模型不得自报 PASSED。",
        "- 模型价格、Token 与剩余额度不可得时保持 UNKNOWN；UNKNOWN 不自动重放。",
        "",
        "## 任务 DAG",
        "",
    ]
    for step in steps:
        lines.append("- `%s` %s · %s%s%s" % (
            step.get("step_id"), step.get("title"), step.get("agent") or "auto",
            (" · " + str(step.get("model")) if step.get("model") else ""),
            (" ← " + ", ".join(step.get("depends_on") or []) if step.get("depends_on") else "")))
    lines += ["", "## 产物清单", ""]
    for step in steps:
        for art in step.get("expected_artifacts") or []:
            lines.append("- `%s`（%s）" % (art, step.get("step_id")))
    lines += ["", "## 验收条件（原始契约，执行与审查都以此为准）", ""]
    for step in steps:
        for item in step.get("acceptance_criteria") or []:
            lines.append("- `%s` %s" % (step.get("step_id"), item))
    path = project / "inputs" / "contract.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# --------------------------------------------------------------------------
# 继续会话：用磁盘状态回答，不把状态问题当成新目标
# --------------------------------------------------------------------------
_STATUS_WORDS = ("进展", "下一步", "做到哪", "走到哪", "状态", "继续", "完成了吗", "结果如何", "还差")
_STATUS_PREFIXES = ("现在", "目前", "当前", "那", "那么", "接下来", "下一步", "进展", "状态",
                    "做到哪", "走到哪", "继续", "完成了吗", "结果如何", "还差", "告诉我")


# --------------------------------------------------------------------------
# 计划结构：Fastpath / DAG 与用户可读的复杂度
# --------------------------------------------------------------------------
_FASTPATH_EXECUTABLE_ROLES = {"requirements", "implement", "tests", "verify",
                              "review", "summarize", "asset_verify", "analyze",
                              "import_audit"}
REASONING_EFFORTS = ("", "low", "medium", "high")


def _dag_shape(steps) -> dict:
    """从步骤依赖算出层数、最大并行宽度；不预测运行时间。"""
    steps = list(steps or [])
    ids = {str(s.get("step_id") or "") for s in steps}
    depth = {sid: 1 for sid in ids}
    for _ in range(max(1, len(steps))):
        changed = False
        for step in steps:
            sid = str(step.get("step_id") or "")
            deps = [str(d) for d in (step.get("depends_on") or []) if str(d) in ids]
            want = 1 + max([depth.get(d, 0) for d in deps] or [0])
            if want > depth.get(sid, 0):
                depth[sid] = want
                changed = True
        if not changed:
            break
    levels = {}
    for sid, value in depth.items():
        levels.setdefault(value, 0)
        levels[value] += 1
    return {
        "step_count": len(steps),
        "depth": max(depth.values()) if depth else 0,
        "max_width": max(levels.values()) if levels else 0,
        "levels": [{"level": k, "steps": v} for k, v in sorted(levels.items())],
    }


def _route_fields(plan_doc: dict, fast_info: dict | None = None) -> dict:
    """给 UI 的可读计划结构。route 只描述实际采用的计划，不冒充执行结果。"""
    steps = plan_doc.get("steps") or []
    shape = _dag_shape(steps)
    source = str(plan_doc.get("source") or "")
    is_fast = source == "FASTPATH_B01" or bool((fast_info or {}).get("dag_bypassed"))
    if is_fast:
        route = "fastpath"
        label = "快速单步"
        complexity = "fastpath"
        reason = "; ".join((fast_info or {}).get("reasons") or []) or "单目标，满足快路径规则"
    else:
        route = "dag"
        label = "完整 DAG"
        if shape["step_count"] >= 5 or shape["depth"] >= 3:
            complexity = "complex"
            label = "复杂 DAG"
        elif shape["step_count"] <= 3 and shape["depth"] <= 2:
            complexity = "simple"
            label = "标准计划"
        else:
            complexity = "standard"
            label = "标准计划"
        reason = str((fast_info or {}).get("reason") or "需要多步骤依赖、审查或约束校验")
    plan_doc["route"] = route
    plan_doc["route_label"] = label
    plan_doc["route_reason"] = reason
    plan_doc["complexity"] = complexity
    plan_doc["dag_stats"] = shape
    plan_doc["fastpath_considered"] = bool(fast_info)
    plan_doc["fastpath_blocked_reason"] = "" if is_fast else str((fast_info or {}).get("reason") or "")
    plan_doc["dag_bypassed"] = is_fast
    return plan_doc


def _try_fastpath(goal: str, mode_key: str, constraints, target: Path):
    """复用 Controller 已实现的 B01 判定；只接受可直接执行的构建快路径。

    本地 run-only 快路径返回 role=execute，当前 Local Worker 没有该角色，
    因此如实回退到完整 DAG，而不是造一个执行不了的“快速”计划。
    """
    try:
        from personal.controller.controller import _fastpath_plan as controller_fastpath
        steps, info = controller_fastpath(goal, mode_key=mode_key,
                                          constraints=list(constraints or []),
                                          project=target)
    except Exception as exc:  # noqa: BLE001 - 快路径不可用不能阻断正常规划
        return None, {"route": "dag", "reason": "fastpath unavailable: %s" % type(exc).__name__}
    info = dict(info or {})
    if not steps:
        return None, info
    if any(str(s.get("role") or "") not in _FASTPATH_EXECUTABLE_ROLES for s in steps):
        return None, {"route": "dag", "reason": "local fastpath role not executable"}
    if str(info.get("route") or "") != "fastpath":
        return None, info
    doc = {
        "schema": SCHEMA, "source": "FASTPATH_B01", "mode": mode_key,
        "goal": goal, "constraints": list(constraints or []), "attachments": [],
        "steps": steps, "step_count": len(steps),
        "notes": ["B01 单目标快路径：跳过完整 DAG（%s）" %
                  ("; ".join(info.get("reasons") or []) or "single objective")],
        "questions": [], "needs_confirmation": False,
        "limits": modes.limits(mode_key),
        "upstream": {"source": "FASTPATH_B01", "route": "fastpath"},
        "telemetry": {},
    }
    return doc, info


def _default_model_for(agent: str, mode_key: str) -> str:
    if agent == "antigravity":
        return "gemini-4-neon-high" if mode_key == "deep" else "gemini-4-hydrogen-medium"
    return ""


def apply_preferences(steps, *, agent: str = "", model: str = "", effort: str = "",
                      scope: str = "implement", mode: str = "balanced") -> list[str]:
    """把用户在面板里的客户端/模型/推理档选择落到计划步骤。"""
    agent = str(agent or "").strip().lower()
    model = str(model or "").strip()
    effort = str(effort or "").strip().lower()
    scope = str(scope or "implement").strip().lower()
    roles = {"implement": {"implement"}, "tests": {"tests"},
             "review": {"review"}, "all": {"implement", "tests", "review"}}.get(scope)
    if not roles:
        raise ValueError("未知调整范围: %s" % scope)
    if effort and effort not in REASONING_EFFORTS:
        raise ValueError("未知 reasoning_effort: %s" % effort)
    changes = []
    for step in steps or []:
        if str(step.get("role") or "") not in roles:
            continue
        before = (step.get("agent"), step.get("model"), step.get("reasoning_effort"))
        if agent:
            step["agent"] = agent
            if agent == "local":
                step["model"] = ""
                step["reasoning_effort"] = ""
            elif not model:
                step["model"] = _default_model_for(agent, mode)
        if model and agent != "local":
            step["model"] = model
        if effort and str(step.get("agent") or "") != "local":
            step["reasoning_effort"] = effort
        after = (step.get("agent"), step.get("model"), step.get("reasoning_effort"))
        if before != after:
            changes.append("%s: %s/%s/%s → %s/%s/%s" % (
                step.get("step_id"), before[0] or "auto", before[1] or "默认",
                before[2] or "默认", after[0] or "auto", after[1] or "默认",
                after[2] or "默认"))
    return changes


def _is_status_question(text: str) -> bool:
    value = str(text or "").strip()
    if len(value) > 40 or not any(word in value for word in _STATUS_WORDS):
        return False
    # 只有"以状态问句开头"才算续接提问；"读懂工程并告诉我下一步"仍是一个新目标。
    return any(value.startswith(prefix) for prefix in _STATUS_PREFIXES)


def _status_snapshot(project: Path) -> dict:
    state_file = project / STATE_NAME / "state.json"
    if not state_file.is_file():
        return {}
    state = core.load_state(project)
    steps = state.get("steps") or []
    if not steps:
        return {}
    counts = {}
    for step in steps:
        key = step.get("status") or "UNKNOWN"
        counts[key] = counts.get(key, 0) + 1
    pending = [s for s in steps if s.get("status") not in ("COMPLETED", "SKIPPED")]
    nxt = pending[0] if pending else None
    missing = []
    for step in steps:
        for art in step.get("artifacts") or []:
            rel = art.get("path") if isinstance(art, dict) else art
            if rel and not (project / str(rel)).is_file():
                missing.append(str(rel))
    review = state.get("review") or {}
    return {"goal": state.get("goal") or "", "counts": counts, "total": len(steps),
            "next": ({k: nxt.get(k) for k in ("step_id", "title", "status", "reason_code", "agent")}
                     if nxt else None),
            "review": review.get("conclusion") or review.get("status") or "",
            "missing_artifacts": missing[:6], "updated": state.get("updated") or ""}


def _render_status(snap: dict) -> str:
    parts = ["当前目标：%s" % (snap.get("goal") or "(未记录)"),
             "进度：%s（共 %d 步）" % (
                 "、".join("%s=%d" % (k, v) for k, v in sorted(snap["counts"].items())), snap["total"])]
    if snap.get("review"):
        parts.append("审查结论：%s" % snap["review"])
    if snap.get("next"):
        nxt = snap["next"]
        line = "下一步：%s %s（当前 %s" % (nxt.get("step_id"), nxt.get("title"), nxt.get("status"))
        if nxt.get("reason_code"):
            line += " / %s" % nxt["reason_code"]
        parts.append(line + "）")
    else:
        parts.append("下一步：所有步骤已完成，可读 results/FINAL_DELIVERY.md 或开新目标")
    if snap.get("missing_artifacts"):
        parts.append("缺失产物：%s" % "、".join(snap["missing_artifacts"]))
    return "\n".join(parts)


# --------------------------------------------------------------------------
# 对话入口
# --------------------------------------------------------------------------
def chat(*, project=None, text: str, mode: str = modes.DEFAULT_MODE,
         attachments=None, constraints=None, display_name: str = "",
         session_id: str = "", preferred_agent: str = "", preferred_model: str = "",
         reasoning_effort: str = "") -> dict:
    text = str(text or "").strip()
    if not text:
        raise ValueError("请先描述你要做什么（自然语言目标不能为空）")
    mode_key = modes.normalize(mode)
    resolved = resolve_project(project, text, display_name)
    target = Path(resolved["project"])

    session = None
    if session_id:
        try:
            session = sessions.load(target, session_id)
        except FileNotFoundError:
            session = None
    if session is None:
        session = sessions.latest(target) or sessions.create(target, text[:80], mode_key)
    sessions.append(target, session["id"], "user", text,
                    kind="chat", meta={"mode": mode_key, "attachments": len(attachments or [])})

    # 续接时先回答"现在到哪了"，不要把一个状态问题当成新的目标重新规划。
    if _is_status_question(text):
        status = _status_snapshot(target)
        if status:
            reply = _render_status(status)
            sessions.append(target, session["id"], "agent", reply, kind="status")
            return {"schema": SCHEMA, "session_id": session["id"], "project": rec_rel(target),
                    "abs_project": str(target), "created": resolved["created"], "mode": mode_key,
                    "imported": resolved.get("imported", False), "reply": reply,
                    "status_snapshot": status, "draft_id": "",
                    "draft": {"id": "", "status_only": True},
                    "preview": {"status_only": True}}

    ingested = ingest_attachments(target, attachments)
    parsed = planner.parse_goal(text)
    all_constraints = list(dict.fromkeys(list(constraints or []) + parsed["constraints"]))
    _write_inputs(target, parsed["goal"], all_constraints, ingested)

    goal = core.load_state(target).get("goal", "") if (target / STATE_NAME / "state.json").is_file() else ""
    if not goal:
        # 空工程（刚创建/刚导入）才用对话内容作为项目目标；已有目标的工程不覆盖。
        core_state = core.load_state(target)
        core_state["goal"] = parsed["goal"]
        (target / "inputs" / "goal.md").write_text(parsed["goal"] + "\n", encoding="utf-8")
        core.save_state(target, core_state)

    existing = _inspect_existing(target, resolved.get("imported") or
                                 (target / "inputs" / "import_manifest.json").is_file())
    fast_doc, fast_info = _try_fastpath(parsed["goal"], mode_key, all_constraints, target)
    if fast_doc:
        plan_doc = fast_doc
        plan_doc["attachments"] = ingested
        plan_doc["existing"] = existing
    else:
        plan_doc = planner.plan(parsed["goal"], mode=mode_key, constraints=all_constraints,
                                attachments=ingested, project=target, existing=existing)
    if str(preferred_agent or preferred_model or reasoning_effort or "").strip():
        try:
            pref_changes = apply_preferences(
                plan_doc.get("steps") or [], agent=preferred_agent, model=preferred_model,
                effort=reasoning_effort, scope="implement", mode=mode_key)
            if pref_changes:
                plan_doc.setdefault("notes", []).append(
                    "已应用执行偏好：" + "；".join(pref_changes))
        except ValueError as exc:
            plan_doc.setdefault("notes", []).append("执行偏好未应用：%s" % exc)
        check = modes.check_steps(mode_key, plan_doc.get("steps") or [])
        if not check["ok"]:
            plan_doc.setdefault("notes", []).append(
                "偏好与模式约束冲突：" + "；".join(v["reason"] for v in check["violations"][:3]))
    _route_fields(plan_doc, fast_info)
    plan_doc["id"] = "DRAFT-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")
    plan_doc["session_id"] = session["id"]
    plan_doc["revision"] = 0
    plan_doc["applied"] = False
    plan_doc["existing"] = existing
    plan_doc["project"] = rec_rel(target)
    save_draft(target, plan_doc)

    memory.remember(target, "goal", parsed["goal"], meta={"session": session["id"]})
    for item in all_constraints:
        memory.remember(target, "constraint", item, meta={"session": session["id"]})
    for item in ingested:
        if item.get("status") == "INGESTED":
            memory.remember(target, "artifact", "附带到项目材料：%s" % item["path"],
                            meta={"sha256": item.get("sha256")})

    reply = render_reply(plan_doc)
    sessions.append(target, session["id"], "agent", reply, kind="plan",
                    meta={"draft_id": plan_doc["id"], "mode": mode_key})
    return {
        "schema": SCHEMA,
        "session_id": session["id"],
        "project": rec_rel(target),
        "abs_project": str(target),
        "created": resolved["created"],
        "imported": resolved["imported"],
        "mode": mode_key,
        "draft": plan_doc,
        "draft_id": plan_doc.get("id"),
        "source": plan_doc.get("source"),
        "step_count": len(plan_doc.get("steps") or []),
        "route": plan_doc.get("route"),
        "route_label": plan_doc.get("route_label"),
        "route_reason": plan_doc.get("route_reason"),
        "complexity": plan_doc.get("complexity"),
        "dag_stats": plan_doc.get("dag_stats"),
        "dag_bypassed": plan_doc.get("dag_bypassed"),
        "preview": planner.summarize_for_user(plan_doc),
        "reply": reply,
        "attachments": ingested,
    }


def _inspect_existing(project: Path, imported) -> dict:
    """已有工程摸底：只为"审计型计划"提供事实，不做任何修改。"""
    has_manifest = (project / "inputs" / "import_manifest.json").is_file()
    info = {"imported": bool(imported) or has_manifest,
            "has_tests": (project / "tests").is_dir(),
            "has_src": (project / "src").is_dir(),
            "has_manifest": has_manifest,
            "files": 0, "entry": ""}
    exts = {}
    for root, dirs, files in os.walk(project):
        dirs[:] = [d for d in dirs if d not in
                   {".git", ".venv", "node_modules", "__pycache__", STATE_NAME}]
        for name in files:
            info["files"] += 1
            exts[Path(name).suffix.lower()] = exts.get(Path(name).suffix.lower(), 0) + 1
            if not info["entry"] and name in ("main.py", "app.py", "cli.py", "__main__.py"):
                info["entry"] = str(Path(root, name).relative_to(project)).replace(os.sep, "/")
        if info["files"] > 2000:
            break
    info["extensions"] = dict(sorted(exts.items(), key=lambda kv: kv[1], reverse=True)[:10])
    return info


def render_reply(plan_doc: dict) -> str:
    rows = planner.summarize_for_user(plan_doc)["steps"]
    lines = ["已生成 %s 计划（%s，共 %d 步）：" % (
        modes.get(plan_doc["mode"])["label"], plan_doc["source"], len(rows)), ""]
    for row in rows:
        lines.append("%d. [%s] %s · %s%s · 产物 %s" % (
            rows.index(row) + 1, row["step_id"], row["title"], row["agent"],
            ("/" + row["model"]) if row["model"] != "UNKNOWN" else "",
            ", ".join(row["artifacts"])))
    if plan_doc.get("constraints"):
        lines += ["", "约束：" + "；".join(plan_doc["constraints"])]
    for note in plan_doc.get("notes") or []:
        lines.append("· " + note)
    for question in plan_doc.get("questions") or []:
        lines.append("？ " + question)
    lines += ["", "确认后回复“应用计划”开始执行；需要改动就说哪里要改（例如“把实现换成豆包”“去掉独立审查”）。"]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 修改计划
# --------------------------------------------------------------------------
_MODE_WORDS = {"快速": "fast", "fast": "fast", "平衡": "balanced", "balanced": "balanced",
               "深度": "deep", "deep": "deep"}


def revise(project, instruction: str, session_id: str = "") -> dict:
    instruction = str(instruction or "").strip()
    if not instruction:
        raise ValueError("请说明要怎么改计划")
    target = _project_dir(project)
    draft = load_draft(target)
    changes = []

    lowered = instruction.lower()
    # 1) 先处理模式：模式决定步骤结构（快速没有独立审查、深度有），因此重建结构。
    new_mode = None
    for word, key in _MODE_WORDS.items():
        if word in lowered:
            new_mode = key
            break
    if new_mode and new_mode != draft.get("mode"):
        old_label = modes.get(draft.get("mode"))["label"]
        replanned = planner.plan(draft.get("goal", ""), mode=new_mode,
                                 constraints=draft.get("constraints") or [],
                                 attachments=draft.get("attachments") or [],
                                 project=target, existing=draft.get("existing"))
        for keep in ("id", "session_id", "project", "existing", "upstream"):
            if keep in draft:
                replanned[keep] = draft[keep]
        replanned["revision"] = int(draft.get("revision") or 0)
        replanned["applied"] = False
        draft = replanned
        changes.append("执行模式 %s → %s，并按新模式重建步骤结构" % (
            old_label, modes.get(new_mode)["label"]))

    # 删掉某类步骤（审查 / 独立审查）
    if re.search(r"(去掉|删除|不要|取消)[^，。]*?审查", instruction):
        only_independent = "独立" in instruction
        kept = []
        for step in draft["steps"]:
            if step.get("role") == "review":
                if only_independent and str(step.get("step_id", "")).endswith("B"):
                    continue
                if not only_independent:
                    continue
            kept.append(step)
        if len(kept) != len(draft["steps"]):
            draft["steps"] = _repoint(kept)
            changes.append("已移除%s审查步骤并重接依赖" % ("独立" if only_independent else "全部"))

    # 更换执行者
    agent_map = {"豆包": "doubao", "doubao": "doubao", "antigravity": "antigravity",
                 "本地": "local", "local": "local"}
    if "实现" in instruction or "测试" in instruction or "审查" in instruction:
        for word, agent in agent_map.items():
            if word in lowered:
                role = ("implement" if "实现" in instruction else
                        "tests" if "测试" in instruction else "review")
                for step in draft["steps"]:
                    step_role = step.get("role")
                    role_matches = (step_role == role or
                                    (role == "tests" and step_role == "test_authoring"))
                    if role_matches:
                        if step.get("agent") != agent:
                            step["agent"] = agent
                            if agent == "antigravity":
                                # 换回 Antigravity 时必须给出合法模型，否则下游判 MODEL_INVALID
                                if not str(step.get("model") or "").strip():
                                    step["model"] = ("gemini-4-neon-high"
                                                     if draft.get("mode") == "deep"
                                                     else "gemini-4-hydrogen-medium")
                            else:
                                step["model"] = ""
                            changes.append("%s 步骤改用 %s" % (step["step_id"], agent))
                break

    # 改产物路径
    match = re.search(r"产物[^，。]*?([A-Za-z0-9_./\-]+\.(py|html|md|json|txt))", instruction)
    if match:
        new_path = match.group(1).lstrip("./")
        for step in draft["steps"]:
            if step.get("role") == "implement":
                old = step["expected_artifacts"][0]
                step["expected_artifacts"] = [new_path]
                changes.append("实现产物 %s → %s" % (old, new_path))

    # 增加一步
    if instruction.startswith("增加") or "加一步" in instruction:
        title = re.sub(r"^(增加|加)(一步|一个步骤)?[：:，,]?", "", instruction).strip() or "补充步骤"
        sid = "STEP-05C"
        base = next((s for s in draft["steps"] if s.get("role") == "summarize"), None)
        if base:
            new_step = {
                "step_id": sid, "title": title, "role": "implement", "agent": draft.get("mode") == "fast" and "doubao" or "antigravity",
                "task_type": "simple_implementation", "model": "",
                "expected_artifacts": ["docs/%s.md" % slug_from(title, 12)],
                "depends_on": ["STEP-01"],
                "prompt": "补充要求：%s\n目标：%s" % (title, draft.get("goal", "")),
            }
            draft["steps"].insert(len(draft["steps"]) - 1, new_step)
            changes.append("新增步骤 %s" % sid)

    if not changes:
        # 兜底：当作追加约束，重新规划（保留原目标）
        constraint = "修改要求：%s" % instruction
        draft.setdefault("constraints", []).append(constraint)
        redo = planner.plan(draft.get("goal", ""), mode=draft.get("mode", "balanced"),
                            constraints=draft["constraints"], attachments=draft.get("attachments") or [],
                            project=target)
        requested_role = ("implement" if "实现" in instruction else
                          "tests" if "测试" in instruction else
                          "review" if "审查" in instruction else "")
        requested_agent = next((agent for name, agent in agent_map.items()
                                if name in lowered), "")
        if requested_role and requested_agent:
            apply_preferences(redo.get("steps") or [], agent=requested_agent,
                              scope=requested_role, mode=redo.get("mode", "balanced"))
        keep = {k: draft[k] for k in ("id", "session_id", "project", "existing") if k in draft}
        redo.update(keep)
        redo["revision"] = int(draft.get("revision") or 0) + 1
        redo["applied"] = False
        draft = redo
        changes.append("已按新要求重新规划（第 %d 版）" % (redo["revision"] + 1))

    draft["revision"] = int(draft.get("revision") or 0) + 1
    check = planner.validate_steps(draft["steps"])
    if not check["ok"]:
        raise ValueError("修改后的计划不合法: %s" % "; ".join(check["problems"][:4]))
    _route_fields(draft)
    save_draft(target, draft)

    session_id = session_id or draft.get("session_id") or ""
    if session_id:
        try:
            sessions.append(target, session_id, "user", instruction, kind="revise")
            sessions.append(target, session_id, "agent",
                            "已修改计划：" + "；".join(changes), kind="plan",
                            meta={"draft_id": draft.get("id"), "mode": draft.get("mode")})
        except FileNotFoundError:
            pass
    memory.remember(target, "decision", "修改计划：%s → %s" % (instruction, "; ".join(changes)))
    return {"schema": SCHEMA, "changes": changes, "draft": draft,
            "mode": draft.get("mode"), "revision": draft.get("revision"),
            "step_count": len(draft.get("steps") or []),
            "preview": planner.summarize_for_user(draft)}


def tune(project, *, agent: str = "", model: str = "", effort: str = "",
         scope: str = "implement") -> dict:
    """面板的结构化调整：客户端 / 模型 / reasoning_effort，不经过自然语言猜测。"""
    target = _project_dir(project)
    draft = load_draft(target)
    mode_key = modes.normalize(draft.get("mode") or modes.DEFAULT_MODE)
    changes = apply_preferences(draft.get("steps") or [], agent=agent, model=model,
                                effort=effort, scope=scope, mode=mode_key)
    if not changes:
        return {"schema": SCHEMA, "changes": [], "draft": draft, "mode": mode_key,
                "revision": draft.get("revision"), "step_count": len(draft.get("steps") or []),
                "preview": planner.summarize_for_user(draft)}
    check = modes.check_steps(mode_key, draft.get("steps") or [])
    if not check["ok"]:
        raise ValueError("客户端/模型与 %s 模式约束冲突：%s" % (
            mode_key, "；".join(v["reason"] for v in check["violations"][:4])))
    draft["revision"] = int(draft.get("revision") or 0) + 1
    draft["applied"] = False
    _route_fields(draft)
    save_draft(target, draft)
    memory.remember(target, "decision", "面板调整执行者：%s" % "；".join(changes))
    return {"schema": SCHEMA, "changes": changes, "draft": draft, "mode": mode_key,
            "revision": draft.get("revision"), "step_count": len(draft.get("steps") or []),
            "route": draft.get("route"), "complexity": draft.get("complexity"),
            "preview": planner.summarize_for_user(draft)}


def _repoint(steps: list[dict]) -> list[dict]:
    """删除步骤后，把悬空依赖重接到仍存在的步骤上。"""
    known = {s["step_id"] for s in steps}
    for step in steps:
        deps = [d for d in step.get("depends_on") or [] if d in known]
        if not deps and step.get("role") != "requirements":
            deps = sorted(known - {step["step_id"]})[:1] if known else []
        step["depends_on"] = deps
    return steps


# --------------------------------------------------------------------------
# 应用 / 执行
# --------------------------------------------------------------------------
def apply(project, session_id: str = "", mode: str = "") -> dict:
    target = _project_dir(project)
    draft = load_draft(target)
    state = core.load_state(target)
    if any(s.get("status") == "RUNNING" for s in state.get("steps") or []):
        raise ValueError("有步骤正在执行，不能覆盖当前任务 DAG")

    mode_key = modes.normalize(mode or draft.get("mode") or modes.DEFAULT_MODE)
    goal = str(draft.get("goal") or "").strip()
    if not goal:
        raise ValueError("计划缺少目标，无法应用")
    constraints = draft.get("constraints") or []

    (target / "inputs").mkdir(parents=True, exist_ok=True)
    (target / "inputs" / "goal.md").write_text(goal + "\n", encoding="utf-8")
    result = core.configure_steps(target, draft["steps"], goal=goal)
    write_contract(target, goal, constraints, draft["steps"])

    state = core.load_state(target)
    changed = modes.apply_to_state(state, mode_key)
    state["v14"].update({
        "plan": {"draft_id": draft.get("id"), "source": draft.get("source"),
                 "revision": draft.get("revision"), "applied_at": _now()},
        "session_id": session_id or draft.get("session_id") or "",
    })
    has_review = any(s.get("role") == "review" for s in draft["steps"])
    if not has_review:
        state["review"]["status"] = "NOT_REQUIRED"
        state["review"]["local_conclusion"] = "NO_REVIEW_STEP"
    else:
        state["review"]["status"] = "PENDING"
    core.save_state(target, state)
    core.append_event(target, {"kind": "V14_PLAN_APPLIED", "draft_id": draft.get("id"),
                               "mode": mode_key, "steps": [s["step_id"] for s in draft["steps"]]})

    draft["applied"] = True
    draft["applied_at"] = _now()
    draft["mode"] = mode_key
    save_draft(target, draft)

    memory.remember(target, "decision",
                    "应用计划 %s（%s 模式，%d 步，来源 %s）" % (
                        draft.get("id"), modes.get(mode_key)["label"],
                        len(draft["steps"]), draft.get("source")),
                    meta={"mode": mode_key, "draft_id": draft.get("id")})

    if session_id or draft.get("session_id"):
        sid = session_id or draft["session_id"]
        try:
            sessions.append(target, sid, "system", "计划已应用，可以开始执行。", kind="decision",
                            meta={"draft_id": draft.get("id"), "mode": mode_key})
        except FileNotFoundError:
            pass
    return {"schema": SCHEMA, "status": "APPLIED", "configured": result,
            "mode": mode_key, "mode_change": changed,
            "steps": [s["step_id"] for s in draft["steps"]],
            "review_required": has_review}


def discard(project) -> dict:
    target = _project_dir(project)
    path = draft_path(target)
    if path.is_file():
        path.unlink()
        return {"discarded": True}
    return {"discarded": False}


def execute(project, mode: str = "", repair_rounds: int | None = None,
            session_id: str = "") -> dict:
    """执行；草稿未应用时先应用（等价于用户"确认并开始"）。"""
    from personal.v14 import adaptive

    target = _project_dir(project)
    state = core.load_state(target)
    draft_exists = draft_path(target).is_file()
    if draft_exists and not load_draft(target).get("applied"):
        apply(target, session_id=session_id, mode=mode)
    elif mode:
        state = core.load_state(target)
        changed = modes.apply_to_state(state, mode)
        core.save_state(target, state)
        core.append_event(target, {"kind": "V14_MODE_CHANGED", **changed})
    mode_key = modes.state_mode(core.load_state(target))
    result = adaptive.run(target, mode_key, max_rounds=repair_rounds, session_id=session_id)
    records = adaptive.collect(target)
    return {"schema": SCHEMA, "mode": mode_key, "outcome": result,
            "execution": records.get("latest"),
            "status": result.get("status")}
