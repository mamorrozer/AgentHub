"""AgentHub V1.3 个人版 · 多项目工作台后端。

复用关系：
  * 任务状态唯一来源仍是项目 `.agenthub_personal/state.json`（personal.core）。
  * 本模块只增加项目注册表、模板载入、进程启动记录与只读视图；
    不建立第二套调度器，不缓存一份可变的“面板任务状态”。
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from personal import core, routing, telemetry, templates  # type: ignore
from personal import runtime as _runtime  # type: ignore

# 运行区（state / 日志 / 项目记忆 / 项目目录）与冻结发行树分离。
PANEL_STATE = _runtime.panel_state()
REGISTRY_PATH = PANEL_STATE / "projects.json"
PROCESS_PATH = PANEL_STATE / "processes.json"
LOCK = threading.RLock()
UNKNOWN = "UNKNOWN"
EXCLUDED_PROJECT_MARKERS = ("cancel_agy", "probe", "handoff_verify")
_EXCLUDED_EXACT = {"v13_cancel_thread", "v13_cancel_thread2", "v13_cancel_thread3",
                   "v13_cancel_thread4", "v13_cancel_thread5"}


# --------------------------------------------------------------------------
# 基础
# --------------------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    import uuid
    tmp = path.with_suffix(path.suffix + ".tmp.%d.%s" % (os.getpid(), uuid.uuid4().hex[:8]))
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(path))


def resolve(project) -> Path:
    """U07: one resolver for Panel too.

    Accepted forms: project_id, short name, alias, registered state_root /
    workspace_root, or a relative path interpreted against the AgentHub data
    root (Panel's documented base).  Ambiguity is reported, never guessed.
    """
    if not project or not str(project).strip():
        raise ValueError("请提供 project")
    from agenthub_project_identity import paths as _paths
    text = _paths.clean(project)
    cwd = str(_runtime.data_root()) if (_paths.has_separator(text)
                                        and not _paths.is_absolute(text)) else None
    try:
        record = _identity().resolve(text, cwd=cwd, allow_unregistered_path=False)
    except Exception as exc:  # noqa: BLE001 - map identity errors to panel errors
        code = getattr(exc, "code", "")
        if code in ("E_PROJECT_NOT_FOUND", "E_PROJECT_NOT_REGISTERED"):
            raise FileNotFoundError("项目未初始化或不存在: %s" % text) from exc
        raise ValueError("%s: %s" % (code or type(exc).__name__, exc)) from exc
    p = Path(record["state_root"])
    if not (p / ".agenthub_personal" / "state.json").is_file():
        raise FileNotFoundError("项目未初始化或不存在: %s" % p)
    return p.resolve()


def _identity():
    from agenthub_project_identity import Resolver
    return Resolver()


def identity_of(project) -> dict:
    """Identity view used by list_projects / view / create / register."""
    record = _identity().resolve(project, allow_unregistered_path=True)
    return {"project_id": record["project_id"],
            "display_name": record["display_name"],
            "short_name": record["short_name"],
            "state_root": record["state_root"],
            "workspace_root": record["workspace_root"],
            "kind": record["kind"],
            "registered": record["registered"]}


def rel(project: Path) -> str:
    return _runtime.rel_to_data(project)


def _seed_registry() -> dict:
    entries = []
    seeds = [
        ("demo/v12_collab", "V1.2 calc 基线（历史 PARTIAL）", "V1.2 真实豆包测试资产，保留原始 PARTIAL 记录"),
        ("demo/v13_smoke_agy", "原生 agy 冒烟验证", "Task39 A 组真实单步与续接证据"),
        ("demo/v13_cancel_thread6", "原生 agy 取消验证", "Task39 A 组真实取消证据"),
    ]
    for path, name, note in seeds:
        p = _runtime.resolve(path)
        if (p / ".agenthub_personal" / "state.json").is_file():
            entries.append({"path": path, "display_name": name, "goal": note,
                            "template_id": None, "created_at": _now(), "registered": True})
    return {"schema": "agenthub.panel.projects/1", "projects": entries}


def _registry() -> dict:
    doc = _read_json(REGISTRY_PATH, None)
    if not isinstance(doc, dict) or not isinstance(doc.get("projects"), list):
        doc = _seed_registry()
        _write_json(REGISTRY_PATH, doc)
    return doc


def _save_registry(doc: dict) -> None:
    doc["updated_at"] = _now()
    _write_json(REGISTRY_PATH, doc)


def _counts(state: dict) -> dict:
    statuses = [str(s.get("status") or UNKNOWN) for s in state.get("steps", [])]
    return {
        "total": len(statuses),
        "completed": statuses.count("COMPLETED"),
        "running": statuses.count("RUNNING"),
        "pending": statuses.count("PENDING"),
        "failed": statuses.count("FAILED") + statuses.count("BLOCKED") + statuses.count("BLOCKED_BY_DEP"),
        "cancelled": statuses.count("CANCELLED"),
        "uncertain": statuses.count("UNCERTAIN"),
    }


def list_projects() -> dict:
    reg = _registry()
    names = {e.get("path"): e for e in reg.get("projects", [])}
    items = []
    seen = set()
    for base in ("projects",):
        root = _runtime.projects_root()
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.name in _EXCLUDED_EXACT:
                continue
            if any(m in child.name for m in EXCLUDED_PROJECT_MARKERS):
                continue
            state_file = child / ".agenthub_personal" / "state.json"
            if not state_file.is_file():
                continue
            state = _read_json(state_file, {})
            key = rel(child)
            seen.add(key)
            entry = names.get(key, {})
            items.append({
                "path": key,
                "display_name": entry.get("display_name") or child.name,
                "goal": entry.get("goal") or str(state.get("goal") or "")[:200],
                "template_id": entry.get("template_id"),
                "mode": (state.get("v14") or {}).get("mode") or "",
                "mode_label": (state.get("v14") or {}).get("label") or "",
                "counts": _counts(state),
                "updated_at": state.get("updated_at") or UNKNOWN,
                "hash": child.name,
                "kind": base,
                "registered": key in names,
                "has_partial_evidence": (child / "v12_demo_summary.json").is_file(),
                "has_tests": (child / "tests").is_dir(),
            })
    # 注册但尚未被扫描到的路径也保留（可能是外部绝对路径）
    for key, entry in names.items():
        if key in seen:
            continue
        p = Path(key)
        if p.is_dir() and (p / ".agenthub_personal" / "state.json").is_file():
            state = _read_json(p / ".agenthub_personal" / "state.json", {})
            items.append({"path": key, "display_name": entry.get("display_name") or p.name,
                          "goal": entry.get("goal") or str(state.get("goal") or "")[:200],
                          "template_id": entry.get("template_id"), "counts": _counts(state),
                          "updated_at": state.get("updated_at") or UNKNOWN, "hash": p.name,
                          "kind": "external", "registered": True,
                          "has_partial_evidence": False, "has_tests": (p / "tests").is_dir()})
    items.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
    _attach_identity(items)
    return {"schema": "agenthub.panel.projects-view/1", "projects": items,
            "total": len(items),
            "note": "项目状态来自各自 state.json；面板不维护第二份任务状态。"}


def _attach_identity(items: list) -> None:
    """U07: every panel row carries the same identity MCP/CLI report."""
    from agenthub_project_identity import paths as _paths
    try:
        resolver = _identity()
        rows = resolver.list_projects(include_unregistered=True)
    except Exception:  # noqa: BLE001 - the panel must still render without identity
        return
    by_state = {_paths.norm_key(r.get("state_root") or ""): r for r in rows}
    for item in items:
        resolved = by_state.get(_paths.norm_key(_runtime.resolve(item.get("path") or "")))
        if resolved is None:
            continue
        item["project_id"] = resolved.get("project_id")
        item["short_name"] = resolved.get("short_name")
        item["state_root"] = resolved.get("state_root")
        item["workspace_root"] = resolved.get("workspace_root")
        item["identity_kind"] = resolved.get("kind")
        item["discoverable"] = bool(resolved.get("registered"))


def create_project(display_name: str, goal: str, template_id: str | None = None,
                   folder: str | None = None) -> dict:
    name = str(display_name or "").strip()
    goal = str(goal or "").strip()
    if not name:
        raise ValueError("项目名称不能为空")
    if not goal:
        raise ValueError("项目目标不能为空")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = str(folder or "").strip() or ("proj_" + stamp)
    if any(ch in slug for ch in "\\/:"):
        raise ValueError("folder 只能是单层目录名")
    root = _runtime.projects_root()
    root.mkdir(parents=True, exist_ok=True)
    target = (root / slug).resolve()
    if target.exists():
        raise ValueError("项目目录已存在: %s" % rel(target))
    target.mkdir(parents=True)
    core.project_init(target, goal)
    core.append_event(target, {"kind": "PROJECT_CREATED_BY_PANEL", "display_name": name,
                               "template_id": template_id or ""})
    if template_id:
        apply_template(target, template_id)
    reg = _registry()
    reg["projects"].append({"path": rel(target), "display_name": name, "goal": goal,
                            "template_id": template_id, "created_at": _now(),
                            "registered": True})
    _save_registry(reg)
    try:
        ident = _identity().register(state_root=target, display_name=name,
                                     origin="panel_create", note="created from panel",
                                     allow_name_conflict=True)
    except Exception:  # noqa: BLE001 - creation already succeeded; identity is repairable
        ident = identity_of(target)
    return {"path": rel(target), "display_name": name, "template_id": template_id,
            "project_id": ident.get("project_id"),
            "state_root": ident.get("state_root") or str(target),
            "workspace_root": ident.get("workspace_root") or str(target),
            "state": core.status(target)}


def register_project(project, display_name: str, goal: str = "", template_id=None,
                     *, authorize: bool = True, workspace=None,
                     project_id: str | None = None) -> dict:
    from agenthub_project_identity import paths as _paths
    text = _paths.clean(project)
    cwd = str(_runtime.data_root()) if (_paths.has_separator(text)
                                        and not _paths.is_absolute(text)) else None
    p = Path(_identity().resolve(text, cwd=cwd, allow_unregistered_path=True)["state_root"])
    key = rel(p)
    ident = _identity().register(state_root=p, workspace_root=workspace,
                                display_name=display_name or p.name,
                                authorize=authorize, origin="panel_register",
                                note="registered from panel", project_id=project_id)
    reg = _registry()
    for entry in reg["projects"]:
        if entry.get("path") == key:
            entry.update({"display_name": display_name or entry.get("display_name") or p.name,
                          "goal": goal or entry.get("goal") or "",
                          "template_id": template_id if template_id is not None else entry.get("template_id"),
                          "project_id": ident.get("project_id"),
                          "state_root": ident.get("state_root"),
                          "workspace_root": ident.get("workspace_root")})
            _save_registry(reg)
            return {"path": key, "display_name": entry["display_name"], "updated": True,
                    "project_id": ident.get("project_id"),
                    "state_root": ident.get("state_root"),
                    "workspace_root": ident.get("workspace_root")}
    reg["projects"].append({"path": key, "display_name": display_name or p.name,
                            "goal": goal, "template_id": template_id,
                            "project_id": ident.get("project_id"),
                            "state_root": ident.get("state_root"),
                            "workspace_root": ident.get("workspace_root"),
                            "created_at": _now(), "registered": True})
    _save_registry(reg)
    return {"path": key, "display_name": display_name or p.name, "updated": False,
            "project_id": ident.get("project_id"),
            "state_root": ident.get("state_root"),
            "workspace_root": ident.get("workspace_root")}


def apply_template(project, template_id: str) -> dict:
    p = resolve(project)
    tpl = templates.get_template(template_id)
    state = core.load_state(p)
    if any(s.get("status") == "RUNNING" for s in state.get("steps", [])):
        raise ValueError("有任务正在执行，不能覆盖任务 DAG")
    contract = templates.template_contract(template_id, str(state.get("goal") or ""))
    (p / "inputs").mkdir(parents=True, exist_ok=True)
    (p / "inputs" / "contract.md").write_text(contract, encoding="utf-8")
    assets_src = WORKSPACE / tpl["source_dir"] / "assets"
    if assets_src.is_dir():
        assets_dst = p / "assets"
        assets_dst.mkdir(parents=True, exist_ok=True)
        for item in assets_src.iterdir():
            if item.is_file() and item.name != "ASSETS.json":
                shutil.copy2(item, assets_dst / item.name)
    result = core.configure_steps(p, tpl["stages"], goal=None)
    st = core.load_state(p)
    st["config"]["parallel"] = min(2, max(1, len(tpl["stages"])))
    core.save_state(p, st)
    core.append_event(p, {"kind": "TEMPLATE_APPLIED", "template_id": template_id,
                          "title": tpl["title"]})
    return {"template_id": template_id, "title": tpl["title"], **result,
            "contract": rel(p / "inputs" / "contract.md")}


# --------------------------------------------------------------------------
# 项目视图 / 历史 / 产物
# --------------------------------------------------------------------------
def _tail_lines(path: Path, limit: int) -> list[str]:
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return lines[-limit:]


def events(project, limit: int = 120) -> dict:
    p = resolve(project)
    path = p / ".agenthub_personal" / "events.jsonl"
    raw = _tail_lines(path, max(1, min(int(limit or 120), 500)))
    items = []
    for line in raw:
        try:
            items.append(json.loads(line))
        except ValueError:
            items.append({"raw": line})
    return {"events": items, "count": len(items)}


def view(project) -> dict:
    p = resolve(project)
    state = core.load_state(p)
    tasks = {s["step_id"]: s for s in state.get("steps", [])}
    steps = []
    for s in core.status(p)["steps"]:
        src = tasks.get(s["step_id"], {})
        steps.append({**s, "expected_artifacts": src.get("expected_artifacts", []),
                      "routing_profile": src.get("routing_profile", ""),
                      "custom_prompt": src.get("custom_prompt", ""),
                      "model": src.get("model", ""),
                      "role": src.get("role"),
                      "task_type": src.get("task_type"),
                      "session_from": src.get("session_from", "")})
    snaps = telemetry.project_snapshot(state)
    return {
        "schema": "agenthub.panel.project-view/1",
        "project": rel(p),
        "identity": identity_of(p),
        "project_id": identity_of(p).get("project_id"),
        "state_root": str(p),
        "workspace_root": identity_of(p).get("workspace_root"),
        "display_name": (_registry_entry(rel(p)) or {}).get("display_name") or p.name,
        "goal": state.get("goal", ""),
        "config": state.get("config", {}),
        "budget": state.get("budget", {}),
        "control": state.get("control", {}),
        "review": state.get("review", {}),
        "counts": _counts(state),
        "steps": steps,
        "telemetry": snaps,
        "handoffs": state.get("handoffs", []),
        "updated_at": state.get("updated_at", UNKNOWN),
        "process": process_status(p),
        "artifacts": all_artifacts(p),
        "last_events": events(p, 30)["events"],
    }


def _registry_entry(path: str):
    for e in _registry().get("projects", []):
        if e.get("path") == path:
            return e
    return None


def all_artifacts(project) -> dict:
    p = resolve(project)
    state = core.load_state(p)
    items = []
    for s in state.get("steps", []):
        for art in s.get("artifacts", []):
            path = p / str(art.get("path") or "")
            actual = _sha256(path) if path.is_file() else ""
            recorded = str(art.get("sha256") or "")
            items.append({"step_id": s["step_id"], "path": art.get("path"),
                          "sha256": art.get("sha256", UNKNOWN), "bytes": art.get("bytes", UNKNOWN),
                          "missing": bool(art.get("missing")) or not path.is_file(),
                          "verified": bool(recorded and actual and recorded == actual)})
    return {"items": items, "count": len(items)}


def artifact_preview(project, path: str, max_chars: int = 240000) -> dict:
    p = resolve(project)
    target = (p / str(path or "").replace("\\", "/")).resolve()
    try:
        if os.path.commonpath([str(target), str(p)]) != str(p):
            raise ValueError("禁止读取项目目录之外的产物")
    except ValueError:
        raise ValueError("禁止读取项目目录之外的产物")
    if not target.is_file():
        raise FileNotFoundError("产物不存在: %s" % path)
    size = target.stat().st_size
    suffix = target.suffix.lower()
    result = {"path": str(path).replace("\\", "/"), "bytes": size,
              "suffix": suffix, "sha256": _sha256(target)}
    binary = suffix in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".zip", ".exe", ".dll",
                        ".pyc", ".onnx", ".bin", ".pt", ".pth", ".wav", ".mp3", ".mp4"}
    if binary:
        result.update({"binary": True, "preview": "", "note": "二进制产物仅显示元数据"})
        return result
    text = target.read_text(encoding="utf-8", errors="replace")
    truncated = len(text) > max_chars
    result.update({"binary": False, "preview": text[:max_chars], "truncated": truncated,
                   "lines": text.count("\n") + 1})
    return result


def _sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def test_results(project) -> dict:
    p = resolve(project)
    path = p / "results" / "test_results.json"
    doc = _read_json(path, {}) if path.is_file() else {}
    return {"exists": path.is_file(), "path": "results/test_results.json",
            "status": doc.get("status", UNKNOWN), "exit_code": doc.get("exit_code", UNKNOWN),
            "ran_line": doc.get("ran_line", ""),
            "stdout_tail": "\n".join(_tail_lines(p / "results" / "test_stdout.log", 60)),
            "stderr_tail": "\n".join(_tail_lines(p / "results" / "test_stderr.log", 60)),
            "result": doc}


def history(project, limit: int = 250) -> dict:
    p = resolve(project)
    state = core.load_state(p)
    items = []
    for s in state.get("steps", []):
        items.append({"type": "step", "step_id": s["step_id"], "title": s["title"],
                      "agent": s.get("agent"), "model": s.get("model"),
                      "status": s.get("status"), "attempt": s.get("attempt"),
                      "reason_code": s.get("reason_code"), "error": s.get("error"),
                      "started_at": s.get("started_at"), "finished_at": s.get("finished_at"),
                      "attempt_history": s.get("attempt_history", []),
                      "metrics": s.get("metrics")})
    return {"steps": items, "handoffs": state.get("handoffs", []),
            "events": events(p, limit)["events"],
            "review": state.get("review", {})}


def handoff(project, step_id: str, actor: str, note: str) -> dict:
    return core.record_handoff(resolve(project), step_id or None, actor, note)


def repair(project, step_id: str, prompt: str | None, agent: str | None,
           model: str | None, note: str = "") -> dict:
    return core.repair_step(resolve(project), step_id, prompt=prompt, agent=agent,
                            model=model, note=note or "面板显式修复")


def save_dag(project, specs: list[dict], goal: str | None = None) -> dict:
    p = resolve(project)
    if not isinstance(specs, list) or not specs:
        raise ValueError("specs 必须是非空数组")
    if goal:
        result = core.configure_steps(p, specs, goal=goal)
    else:
        result = core.configure_steps(p, specs, goal=None)
    return result


def save_goal(project, goal: str) -> dict:
    p = resolve(project)
    text = str(goal or "").strip()
    if not text:
        raise ValueError("项目目标不能为空")
    state = core.load_state(p)
    state["goal"] = text
    (p / "inputs").mkdir(parents=True, exist_ok=True)
    (p / "inputs" / "goal.md").write_text(text + "\n", encoding="utf-8")
    core.save_state(p, state)
    core.append_event(p, {"kind": "GOAL_UPDATED", "by": "panel"})
    return {"goal": text, "updated_at": state.get("updated_at")}


def routing_view() -> dict:
    return routing.describe_matrix()


def quota_view(project=None) -> dict:
    result = {"schema": "agenthub.panel.quota-view/1", "quota": "UNKNOWN",
              "price": "UNKNOWN", "paid_overage_enabled": False,
              "note": "客户端未提供剩余额度/账单；预设 cost_tier 不是真实计费。"}
    info = routing.available_models()
    result["available_models"] = info
    if project:
        try:
            p = resolve(project)
            state = core.load_state(p)
            result["project_telemetry"] = telemetry.project_snapshot(state)
        except (OSError, ValueError, FileNotFoundError) as exc:
            result["project_telemetry"] = {"error": str(exc), "quota": "UNKNOWN"}
    return result


# --------------------------------------------------------------------------
# 运行进程（通过 CLI 子进程调用唯一调度器）
# --------------------------------------------------------------------------
def _pid_started_at(pid: int):
    """Return the Windows process creation time, or None.

    The panel records only a PID; Windows reuses PIDs, so a live PID is not
    proof that the recorded run is still alive.  A creation-time comparison
    closes that stale-registry hole without adding a process dependency.
    """
    if os.name != "nt" or not pid:
        return None
    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", ctypes.c_ulong),
                    ("dwHighDateTime", ctypes.c_ulong)]
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return None
    created = FILETIME()
    exited = FILETIME()
    kernel = FILETIME()
    user = FILETIME()
    try:
        ok = ctypes.windll.kernel32.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(exited),
            ctypes.byref(kernel), ctypes.byref(user))
        if not ok:
            return None
        ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
        epoch = ticks / 10_000_000.0 - 11644473600.0
        return datetime.fromtimestamp(epoch, tz=timezone.utc)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _pid_alive(pid: int, started_at: str | None = None) -> bool:
    if not pid:
        return False
    try:
        if os.name == "nt":
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
            else:
                return False
        else:
            os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    if started_at:
        try:
            recorded = datetime.fromisoformat(str(started_at))
            if recorded.tzinfo is None:
                recorded = recorded.replace(tzinfo=timezone.utc)
            created = _pid_started_at(int(pid))
            if created and abs((created - recorded.astimezone(timezone.utc)).total_seconds()) > 180:
                return False
        except (OSError, ValueError, TypeError):
            pass
    return True


def _processes() -> dict:
    doc = _read_json(PROCESS_PATH, {"runs": []})
    if not isinstance(doc, dict):
        doc = {"runs": []}
    doc.setdefault("runs", [])
    return doc


def process_status(project) -> dict:
    p = resolve(project)
    key = rel(p)
    doc = _processes()
    latest = None
    for run in doc["runs"]:
        if run.get("project") == key:
            latest = run
    if not latest:
        return {"running": False, "pid": None, "log": "", "run_id": None,
                "note": "当前没有由面板启动的运行进程"}
    alive = _pid_alive(int(latest.get("pid") or 0), latest.get("started_at"))
    return {"running": alive, "pid": latest.get("pid"), "log": latest.get("log"),
            "run_id": latest.get("run_id"), "started_at": latest.get("started_at"),
            "returncode": latest.get("returncode") if not alive else None,
            "note": "进程存活状态来自本地 PID；任务权威状态仍以 state.json 为准。"}


def start_run(project, timeout_seconds: int | None = None) -> dict:
    p = resolve(project)
    st = process_status(p)
    if st["running"]:
        raise ValueError("该项目已有面板启动的运行进程（PID %s）" % st.get("pid"))
    state = core.load_state(p)
    if any(s.get("status") == "RUNNING" for s in state.get("steps", [])):
        raise ValueError("state.json 显示仍有 RUNNING 步骤；先 stop 或等待其结束")
    log_dir = p / ".agenthub_personal" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = log_dir / ("panel_run_%s.log" % stamp)
    cmd = [sys.executable, "-B", "-X", "utf8", str(WORKSPACE / "personal" / "cli.py"),
           "--project", str(p), "run"]
    if timeout_seconds:
        cmd += ["--timeout", str(int(timeout_seconds))]
    env = {**os.environ, "PYTHONPATH": str(WORKSPACE)}
    creation = 0
    if os.name == "nt":
        creation = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    with log_path.open("a", encoding="utf-8") as fh:
        proc = subprocess.Popen(cmd, cwd=str(WORKSPACE), stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, env=env, creationflags=creation)
    run_id = "run_" + stamp
    doc = _processes()
    doc["runs"].append({"run_id": run_id, "project": rel(p), "pid": proc.pid,
                        "log": str(log_path.relative_to(p)).replace(os.sep, "/"),
                        "started_at": _now(), "returncode": None})
    doc["runs"] = doc["runs"][-40:]
    _write_json(PROCESS_PATH, doc)
    core.append_event(p, {"kind": "PANEL_RUN_STARTED", "pid": proc.pid, "run_id": run_id,
                          "log": str(log_path)})
    return {"run_id": run_id, "pid": proc.pid, "log": str(log_path.relative_to(p)).replace(os.sep, "/")}


def run_log(project, max_lines: int = 120) -> dict:
    p = resolve(project)
    st = process_status(p)
    if not st.get("log"):
        return {"log": "", "path": None, "running": False}
    path = p / st["log"]
    return {"log": "\n".join(_tail_lines(path, max_lines)), "path": st["log"],
            "running": st["running"]}


def control(project, action: str) -> dict:
    p = resolve(project)
    result = core.set_control(p, action)
    core.append_event(p, {"kind": "PANEL_CONTROL", "action": action})
    return result
