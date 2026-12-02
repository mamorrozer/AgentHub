#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AgentHub V1.2 面板本地任务存储与能力证据读取。

边界：
  * 只 import personal.core，不修改 core.py；所有 steps 持久化都通过
    core.load_state / core.save_state / core.append_event 完成。
  * 任务状态只有一个真实来源：项目 .agenthub_personal/state.json（由 core 维护）。
    本模块是只读视图 + 显式写操作，不维护第二份任务状态。
  * 不读取凭据、不发起模型请求、不购买额度、不重放失败请求。
  * 能力/模型/额度信息只取自已存在的 registry / CAPABILITY_MATRIX 证据；
    证据里没有的字段一律返回 "UNKNOWN"。
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

PANEL_DIR = Path(__file__).resolve().parent
WORKSPACE = PANEL_DIR.parent.parent
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))
from personal import runtime as _runtime  # noqa: E402

try:
    from personal import core  # type: ignore
except Exception:  # pragma: no cover - core 缺失时让面板降级而不是崩溃
    core = None  # type: ignore

_LOCK = threading.RLock()

UNKNOWN = "UNKNOWN"
TASK_TYPES = ("requirements", "implement", "simple_implementation", "complex_implementation",
              "test", "test_authoring", "review", "code_review", "verify", "repair",
              "test_repair", "summarize", "document_work", "deterministic", "other")
ROLES = ("requirements", "implement", "complex_coding", "architect", "tests",
         "test_authoring", "verify", "review", "repair", "summarize", "asset_verify")
# 可写入 state.steps[].agent 的值。opencode/workbuddy 仍不可选；codex 由
# worker_policy + codex_bridge 的额度/登录/能力门禁决定本次是否真正可派发。
AGENTS = ("local", "doubao", "antigravity", "codex")
WORKFLOW_NAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff]{1,64}$")
STEP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
PROJECT_MARKERS = (".git", "pyproject.toml", "package.json", "requirements.txt",
                   "CMakeLists.txt", "README.md", "README.txt")

# 面板侧的策略事实（不伪装成探测结果）。status 来源均写明。
AGENT_POLICY = {
    "local": {
        "selectable": True,
        "status": None,            # 取矩阵 real_status: NOT_RUN
        "status_source": "personal/clients/CAPABILITY_MATRIX.json",
        "note": "进程内 LocalOnlyAdapter（LOCAL_DETERMINISTIC），无外部 CLI。",
    },
    "doubao": {
        "selectable": True,
        "status": None,            # VERIFIED，取矩阵
        "status_source": "personal/clients/CAPABILITY_MATRIX.json",
        "note": "已完成一次真实请求（VERIFIED），不等于无限授权；每次执行仍需真实产物校验。",
    },
    "antigravity": {
        "selectable": True,
        "status": None,            # VERIFIED_CLI，取矩阵
        "status_source": "personal/clients/CAPABILITY_MATRIX.json (real_status)",
        "note": "V1.3 主路径：原生 agy.exe（SHA-256 固定）；桌面 ConversationService 仅可选回退，不需要 ANTIGRAVITY_* 环境变量。",
    },
    "opencode": {
        "selectable": False,
        "status": "QUOTA_BLOCKED",
        "status_source": "personal/clients/CAPABILITY_MATRIX.json (real_status)",
        "note": "免费额度耗尽：不发送测试请求、不购买额度、不自动重放。默认不可选。",
    },
    "workbuddy": {
        "selectable": False,
        "status": "MANUAL_REQUIRED",
        "status_source": "personal/clients/CAPABILITY_MATRIX.json (real_status)",
        "note": "无可用的官方非交互接口（ACP_INITIALIZE_UNPROVEN）；仅人工交接，默认不可选。",
    },
    "codex": {
        "selectable": True,
        "status": None,
        "status_source": "personal.workers.codex_bridge.state(project)",
        "note": "仅在 config/worker_policy.json 启用、Codex 已登录、能力快照有效且额度守卫放行时执行；否则快速熔断，不消耗模型额度。",
    },
}
AGENT_ORDER = ("local", "doubao", "antigravity", "opencode", "workbuddy", "codex")


# --------------------------------------------------------------------------
# 工具
# --------------------------------------------------------------------------
def _require_core():
    if core is None:
        raise RuntimeError("personal.core 不可用，无法读写任务状态")
    return core


def redact(text) -> str:
    """把构建机用户目录与工作区替换成占位符，避免在 UI 暴露本机绝对路径。"""
    s = str(text)
    home = os.path.expanduser("~")
    if home and home not in ("/", "\\"):
        s = s.replace(home, "~")
    s = s.replace(str(WORKSPACE), "<workspace>")
    return s


def relative_path(path) -> str:
    """工作区内用相对路径保存；工作区外（用户手工输入）保留绝对路径。"""
    p = Path(path).resolve()
    try:
        rel = os.path.relpath(str(p), str(WORKSPACE))
    except ValueError:
        return str(p)
    if rel == "." or rel == ".." or rel.startswith(".." + os.sep):
        return str(p)
    return rel.replace(os.sep, "/")


def resolve_project(project) -> Path:
    if not project or not str(project).strip():
        raise ValueError("请提供 project（工作区内相对路径或绝对路径）")
    p = Path(str(project).strip()).expanduser()
    if not p.is_absolute():
        p = _runtime.resolve(p)
    return p.resolve()


def _within(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath([str(path), str(root)]) == str(root)
    except ValueError:
        return False


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _as_list(value):
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [v.strip() for v in str(value).split(",") if v.strip()]


def _validate_rel_path(value: str, field: str) -> str:
    s = str(value).strip().replace("\\", "/")
    if not s or s.startswith("/") or re.match(r"^[A-Za-z]:", s):
        raise ValueError("%s 必须是工作区内相对路径: %s" % (field, s))
    if ".." in s.split("/"):
        raise ValueError("%s 不允许包含 ..: %s" % (field, s))
    return s


# --------------------------------------------------------------------------
# 项目列举与校验（白名单：工作区；不提供系统盘浏览）
# --------------------------------------------------------------------------
def list_projects():
    roots = [_runtime.data_root()] + ([WORKSPACE] if WORKSPACE != _runtime.data_root() else [])
    for raw in os.environ.get("AGENTHUB_PANEL_PROJECT_ROOTS", "").split(os.pathsep):
        if raw.strip():
            r = Path(raw.strip()).expanduser().resolve()
            if r.is_dir():
                roots.append(r)

    items, seen = [], set()
    for root in roots:
        candidates = [root]
        try:
            for child in sorted(root.iterdir()):
                if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
                    continue
                candidates.append(child)
                try:
                    for grand in sorted(child.iterdir()):
                        if grand.name.startswith(".") or grand.is_symlink() or not grand.is_dir():
                            continue
                        candidates.append(grand)
                except OSError:
                    continue
        except OSError:
            continue

        for c in candidates:
            key = str(c)
            if key in seen or not any(_within(c, r) for r in roots):
                continue
            seen.add(key)
            initialized = (c / ".agenthub_personal" / "state.json").is_file()
            looks_like_project = any((c / marker).exists() for marker in PROJECT_MARKERS)
            if not initialized and not looks_like_project:
                continue
            items.append({
                "path": relative_path(c),
                "display": redact(str(c)),
                "name": c.name or str(c),
                "initialized": initialized,
                "in_workspace": _within(c, WORKSPACE) or _within(c, _runtime.data_root()),
            })
    items.sort(key=lambda x: (not x["initialized"], x["display"].lower()))
    return {"roots": [redact(str(r)) for r in roots], "projects": items,
            "note": "仅列举工作区白名单目录；不提供任意系统盘浏览。"}


def validate_project(project) -> dict:
    p = resolve_project(project)
    exists = p.is_dir()
    in_ws = _within(p, WORKSPACE) or _within(p, _runtime.data_root())
    return {
        "ok": exists,
        "exists": exists,
        "in_workspace": in_ws,
        "initialized": (p / ".agenthub_personal" / "state.json").is_file(),
        "path": relative_path(p) if in_ws else str(p),
        "display": redact(str(p)),
        "reason": "" if exists else "目录不存在或不是文件夹",
        "note": "" if in_ws else "该路径不在工作区白名单内；列举不覆盖它，但手工输入的绝对路径仍按实际路径使用。",
    }


# --------------------------------------------------------------------------
# 任务视图（只读 reflection of state.json）
# --------------------------------------------------------------------------
def _elapsed(started: str, finished: str):
    if not started or not finished:
        return UNKNOWN
    try:
        a = datetime.fromisoformat(started.replace("Z", "+00:00"))
        b = datetime.fromisoformat(finished.replace("Z", "+00:00"))
        return round(max(0.0, (b - a).total_seconds()), 3)
    except (ValueError, TypeError):
        return UNKNOWN


def task_view(step: dict) -> dict:
    artifacts = []
    for a in (step.get("artifacts") or []):
        if isinstance(a, dict):
            sha = a.get("sha256") or UNKNOWN
            missing = bool(a.get("missing"))
            artifacts.append({
                "path": str(a.get("path") or UNKNOWN),
                "sha256": sha,
                "bytes": a.get("bytes", UNKNOWN),
                "verified": bool(sha != UNKNOWN and not missing),
                "missing": missing,
            })
        else:
            artifacts.append({"path": str(a), "sha256": UNKNOWN, "bytes": UNKNOWN,
                              "verified": False, "missing": False})
    started = str(step.get("started_at") or "") or UNKNOWN
    finished = str(step.get("finished_at") or "") or UNKNOWN
    return {
        "step_id": str(step.get("step_id") or UNKNOWN),
        "title": str(step.get("title") or ""),
        "agent": str(step.get("agent") or UNKNOWN),
        "role": str(step.get("role") or UNKNOWN),
        "task_type": str(step.get("task_type") or UNKNOWN),
        "model": str(step.get("model") or UNKNOWN),
        "routing_profile": str(step.get("routing_profile") or UNKNOWN),
        "session_from": str(step.get("session_from") or ""),
        "prompt": str(step.get("custom_prompt") or ""),
        "expected_artifacts": list(step.get("expected_artifacts") or []),
        "depends_on": list(step.get("depends_on") or []),
        "status": str(step.get("status") or UNKNOWN),
        "reason_code": str(step.get("reason_code") or UNKNOWN),
        "attempt": step.get("attempt", UNKNOWN),
        "run_id": str(step.get("run_id") or "") or UNKNOWN,
        "error": str(step.get("error") or ""),
        "model_requested": str(step.get("model_requested") or UNKNOWN),
        "model_observed": str(step.get("model_observed") or UNKNOWN),
        "session_id": str(step.get("antigravity_session_id") or ""),
        "metrics": step.get("metrics") or {},
        "attempt_history": list(step.get("attempt_history") or []),
        "verification": step.get("antigravity_verification") or {},
        "started_at": started,
        "finished_at": finished,
        "elapsed_seconds": _elapsed(started, finished),
        "artifacts": artifacts,
    }


def get_tasks(project) -> dict:
    state = _require_core().load_state(resolve_project(project))
    return {
        "project": relative_path(resolve_project(project)),
        "display": redact(str(resolve_project(project))),
        "updated_at": str(state.get("updated_at") or UNKNOWN),
        "goal": str(state.get("goal") or ""),
        "config": state.get("config", {}),
        "control": state.get("control", {}),
        "review_status": str((state.get("review") or {}).get("status") or UNKNOWN),
        "tasks": [task_view(s) for s in state.get("steps", [])],
        "task_types": list(TASK_TYPES),
        "roles": list(ROLES),
        "agents": list(AGENTS),
        "note": "状态字段原样取自 state.json；无值的字段显示 UNKNOWN，不推断、不补造。",
    }


# --------------------------------------------------------------------------
# 任务写入（显式用户操作）
# --------------------------------------------------------------------------
def _runtime_fields(step: dict) -> dict:
    keys = ("status", "attempt", "run_id", "reason_code", "error", "started_at",
            "finished_at", "artifacts", "stdout_sha256", "stderr_sha256",
            "launch_fact_sha256", "outcome_fact_sha256")
    return {k: step[k] for k in keys if k in step}


def _normalize_task(item, existing=None) -> dict:
    if not isinstance(item, dict):
        raise ValueError("每个任务必须是 JSON 对象")
    step_id = str(item.get("step_id") or "").strip().upper()
    if step_id and existing:
        step_id = str(existing.get("step_id") or step_id).strip().upper()
    if not STEP_ID_RE.fullmatch(step_id):
        raise ValueError("step_id 需为 1-64 位字母/数字/下划线/点/连字符")

    title = str(item.get("title") or "").strip() or str((existing or {}).get("title") or "")
    if not title:
        raise ValueError("任务 %s 缺少 title" % step_id)

    agent = str(item.get("agent") or (existing or {}).get("agent") or "local").strip().lower()
    if agent not in AGENTS:
        raise ValueError("agent 只能是 %s（opencode/workbuddy 不可选）" % ", ".join(AGENTS))
    role = str(item.get("role") or (existing or {}).get("role") or "implement").strip().lower()
    if role not in ROLES:
        raise ValueError("role 只能是 %s" % ", ".join(ROLES))
    task_type = str(item.get("task_type") or (existing or {}).get("task_type") or role).strip().lower() or UNKNOWN
    model = str(item.get("model") or (existing or {}).get("model") or "").strip()
    routing_profile = str(item.get("routing_profile") or (existing or {}).get("routing_profile") or "").strip()
    session_from = str(item.get("session_from") or (existing or {}).get("session_from") or "").strip()
    custom_prompt = str(item.get("prompt") or item.get("custom_prompt")
                        or (existing or {}).get("custom_prompt") or "")

    expected = _as_list(item.get("expected_artifacts"))
    if not expected and existing:
        expected = list(existing.get("expected_artifacts") or [])
    if not expected:
        raise ValueError("任务 %s 需要至少一个 expected_artifacts" % step_id)
    expected = [_validate_rel_path(a, "expected_artifacts") for a in expected]

    deps = _as_list(item.get("depends_on"))
    if not item.get("depends_on") and existing:
        deps = list(existing.get("depends_on") or [])
    deps = [str(d).strip().upper() for d in deps if str(d).strip()]

    task = dict(existing or {})
    task.update({
        "step_id": step_id, "title": title, "agent": agent, "role": role,
        "task_type": task_type, "model": model,
        "routing_profile": routing_profile, "session_from": session_from,
        "custom_prompt": custom_prompt,
        "expected_artifacts": expected, "depends_on": deps,
    })
    for key, default in (("status", "PENDING"), ("attempt", 0), ("run_id", ""),
                         ("reason_code", ""), ("error", ""), ("started_at", ""),
                         ("finished_at", ""), ("artifacts", [])):
        task.setdefault(key, default)
    return task


def _check_dag(tasks) -> None:
    ids = [t["step_id"] for t in tasks]
    if len(ids) != len(set(ids)):
        raise ValueError("step_id 不能重复: %s" % ", ".join(sorted({i for i in ids if ids.count(i) > 1})))
    known = set(ids)
    for t in tasks:
        if t["step_id"] in t["depends_on"]:
            raise ValueError("任务 %s 不能依赖自身" % t["step_id"])
        for dep in t["depends_on"]:
            if dep not in known:
                raise ValueError("任务 %s 依赖了不存在的 step_id: %s" % (t["step_id"], dep))
    done = set()

    def visit(sid, stack):
        if sid in done:
            return
        if sid in stack:
            raise ValueError("依赖存在环: %s" % " -> ".join(stack + [sid]))
        stack.append(sid)
        nxt = next(t for t in tasks if t["step_id"] == sid)
        for dep in nxt["depends_on"]:
            visit(dep, stack)
        stack.pop()
        done.add(sid)

    for t in tasks:
        visit(t["step_id"], [])


def mutate_tasks(project, action: str, payload: dict) -> dict:
    c = _require_core()
    p = resolve_project(project)
    action = str(action or "").strip().lower()
    if action not in ("add", "update", "delete", "set-list", "reset"):
        raise ValueError("未知任务操作: %s（可用 add/update/delete/set-list/reset）" % action)

    with _LOCK:
        state = c.load_state(p)
        steps = state.get("steps") or []
        by_id = {s["step_id"]: s for s in steps}
        if any(s.get("status") == "RUNNING" for s in steps):
            raise ValueError("有任务正在执行，请先停止后再修改任务列表")

        if action == "set-list":
            raw = payload.get("tasks")
            if not isinstance(raw, list) or not raw:
                raise ValueError("set-list 需要提供非空 tasks 数组")
            new_steps = []
            for item in raw:
                sid = str((item or {}).get("step_id") or "").strip().upper()
                base = dict(by_id.get(sid) or {})
                if not base and sid:
                    # step_id 不允许改写，按输入匹配旧步骤即可
                    pass
                new_steps.append(_normalize_task(item, base if base else None))
            _check_dag(new_steps)
            state["steps"] = new_steps
            detail = {"step_ids": [t["step_id"] for t in new_steps]}

        elif action == "add":
            task = _normalize_task(payload.get("task") or payload)
            if task["step_id"] in by_id:
                raise ValueError("step_id 已存在: %s" % task["step_id"])
            trial = steps + [task]
            _check_dag(trial)
            state["steps"] = trial
            detail = {"step_id": task["step_id"]}

        elif action == "update":
            sid = str(payload.get("step_id") or "").strip().upper()
            if sid not in by_id:
                raise ValueError("未知 step_id: %s" % sid)
            task = _normalize_task(payload.get("task") or payload, by_id[sid])
            trial = [task if s["step_id"] == sid else s for s in steps]
            _check_dag(trial)
            state["steps"] = trial
            detail = {"step_id": sid}

        elif action == "delete":
            sid = str(payload.get("step_id") or "").strip().upper()
            if sid not in by_id:
                raise ValueError("未知 step_id: %s" % sid)
            trial = [s for s in steps if s["step_id"] != sid]
            for s in trial:
                s["depends_on"] = [d for d in s.get("depends_on", []) if d != sid]
            _check_dag(trial)
            state["steps"] = trial
            detail = {"step_id": sid}

        else:  # reset：显式用户操作，不是自动改写取消状态
            for s in steps:
                s["status"] = "PENDING"
                s["attempt"] = 0
                s["run_id"] = ""
                s["reason_code"] = ""
                s["error"] = ""
                s["started_at"] = ""
                s["finished_at"] = ""
                s["artifacts"] = []
            state["control"] = {"paused": False, "stop_requested": False}
            detail = {"step_ids": [s["step_id"] for s in steps]}

        # Panel is an entry point, not a back door: every accepted task goes
        # through the same authoritative policy as CLI/Controller/MCP.
        try:
            from personal import authorization
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("authorization policy unavailable: %s" % exc)
        for task in state["steps"]:
            auth = authorization.decide(
                client=str(task.get("agent") or ""), model=task.get("model") or None,
                entrypoint="panel", role=str(task.get("role") or "execute"),
                allow_deferred_model=True)
            if not auth["allowed"]:
                raise PermissionError("%s: %s" % (auth["code"], auth["reason"]))

        c.save_state(p, state)
        c.append_event(p, {"kind": "PANEL_TASKS_" + action.upper(), "by": "panel", "detail": detail})
        return {"action": action, "detail": detail, "task_count": len(state["steps"]),
                "tasks": [task_view(s) for s in state["steps"]]}


# --------------------------------------------------------------------------
# 工作流（可命名配置，保存在 panel/workflows/）
# --------------------------------------------------------------------------
WORKFLOW_DIR = PANEL_DIR / "workflows"


def _workflow_path(name) -> Path:
    name = str(name or "").strip()
    if not WORKFLOW_NAME_RE.fullmatch(name):
        raise ValueError("工作流名称需为 1-64 位字母/数字/中文/下划线/连字符")
    return WORKFLOW_DIR / (name + ".json")


def save_workflow(name, config) -> dict:
    if not isinstance(config, dict):
        raise ValueError("工作流配置必须是 JSON 对象")
    path = _workflow_path(name)
    project = str(config.get("project") or "")
    if project:
        project = relative_path(resolve_project(project))
    payload = {
        "schema": "agenthub.panel.workflow/1",
        "name": str(name).strip(),
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "project": project,
        "project_display": redact(str(resolve_project(project))) if project else UNKNOWN,
        "goal": str(config.get("goal") or ""),
        "agents": str(config.get("agents") or ""),
        "parallel": str(config.get("parallel") or ""),
        "timeout": str(config.get("timeout") or ""),
        "budget": str(config.get("budget") or ""),
        "model": str(config.get("model") or UNKNOWN),
        "default_task_type": str(config.get("default_task_type") or UNKNOWN),
        "tasks": config.get("tasks") or [],
    }
    WORKFLOW_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(path))
    return {"name": payload["name"], "path": redact(str(path)), "project": project,
            "task_count": len(payload["tasks"])}


def list_workflows() -> dict:
    items = []
    if WORKFLOW_DIR.is_dir():
        for path in sorted(WORKFLOW_DIR.glob("*.json")):
            doc = _read_json(path) or {}
            items.append({
                "name": doc.get("name") or path.stem,
                "saved_at": doc.get("saved_at") or UNKNOWN,
                "project": doc.get("project") or UNKNOWN,
                "project_display": doc.get("project_display") or UNKNOWN,
                "task_count": len(doc.get("tasks") or []),
            })
    return {"dir": redact(str(WORKFLOW_DIR)), "workflows": items}


def load_workflow(name) -> dict:
    path = _workflow_path(name)
    doc = _read_json(path)
    if doc is None:
        raise FileNotFoundError("工作流不存在: %s" % name)
    return {"name": doc.get("name") or path.stem, "config": doc,
            "note": "project 为工作区内相对路径时按工作区解析；载入后请核对再执行。"}


def delete_workflow(name) -> dict:
    path = _workflow_path(name)
    if not path.is_file():
        raise FileNotFoundError("工作流不存在: %s" % name)
    path.unlink()
    return {"name": str(name).strip(), "deleted": True}


# --------------------------------------------------------------------------
# 能力 / 模型 / 额度（证据优先，缺失一律 UNKNOWN）
# --------------------------------------------------------------------------
def _read_matrix() -> dict:
    return _read_json(WORKSPACE / "personal" / "clients" / "CAPABILITY_MATRIX.json") or {}


def capabilities() -> dict:
    matrix = _read_matrix()
    rows = []
    for agent in AGENT_ORDER:
        policy = AGENT_POLICY[agent]
        entry = next((c for c in matrix.get("clients", []) if c.get("agent") == agent), {})
        status = policy.get("status") or entry.get("real_status") or UNKNOWN
        model = UNKNOWN
        model_source = UNKNOWN
        real = entry.get("real_request_result") or {}
        if status == "VERIFIED" and real.get("model"):
            model = str(real["model"])
            model_source = "personal/clients/CAPABILITY_MATRIX.json:clients[].real_request_result.model"
        quota = UNKNOWN          # 证据中没有数值额度字段，绝不编造
        quota_source = UNKNOWN
        version = entry.get("version") or UNKNOWN
        rows.append({
            "agent": agent,
            "selectable": policy["selectable"],
            "real_status": status,
            "status_source": policy["status_source"],
            "model": model,
            "model_source": model_source,
            "quota": quota,
            "quota_source": quota_source,
            "version": version,
            "installed": bool(entry.get("installed", False)),
            "block_reason": redact(entry.get("block_reason") or "") or UNKNOWN,
            "evidence": redact(entry.get("real_request_evidence") or "") or UNKNOWN,
            "note": policy["note"],
        })
    return {
        "schema": "agenthub.panel.capabilities/1",
        "agents": rows,
        "task_types": list(TASK_TYPES),
        "roles": list(ROLES),
        "defaults": {"model": UNKNOWN, "quota": UNKNOWN, "task_type": "implement"},
        "note": "模型/额度只显示证据中真实存在的字段；没有就是 UNKNOWN。状态不是可用性承诺。",
    }
