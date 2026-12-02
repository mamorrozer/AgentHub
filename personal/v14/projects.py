"""AgentHub V1.4 · 项目管理：新建、导入外部工程、多项目并行。

原则：
  * 项目状态仍然只来自各自项目的 `state.json`；这里只维护"注册表/进程记录"。
  * 导入外部工程默认**复制**到 `projects/` 下再初始化 AgentHub 状态，
    不改动原始目录；只有显式要求 `link` 才在原目录就地初始化。
  * 不读取、不修改任何系统账户、全局配置或注册表。
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from personal import core
from personal import runtime as _runtime
from personal.v14 import memory, modes

WORKSPACE = Path(__file__).resolve().parents[2]  # 只用于代码/CLI 路径
STATE_NAME = ".agenthub_personal"
PANEL_STATE = _runtime.panel_state()
PARALLEL_PATH = PANEL_STATE / "parallel.json"
UNKNOWN = "UNKNOWN"

SKIP_DIRS = {".venv", "venv", "node_modules", "__pycache__", ".git", "dist", "build",
             ".mypy_cache", ".pytest_cache", STATE_NAME, "tools"}
MAX_FILES = 20000
MAX_BYTES = 800 * 1024 * 1024


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _rel(path: Path) -> str:
    try:
        return _runtime.rel_to_data(path)
    except ValueError:
        return str(Path(path).resolve())


def _workbench():
    from personal import workbench  # 延迟导入，复用 V1.3 的项目注册表与进程记录
    return workbench


# --------------------------------------------------------------------------
# 新建
# --------------------------------------------------------------------------
def create(display_name: str, goal: str, folder: str | None = None,
           template_id: str | None = None, mode: str = modes.DEFAULT_MODE) -> dict:
    wb = _workbench()
    result = wb.create_project(display_name, goal, template_id, folder)
    target = _runtime.resolve(result["path"])
    state = core.load_state(target)
    modes.apply_to_state(state, mode)
    core.save_state(target, state)
    memory.remember(target, "goal", goal)
    core.append_event(target, {"kind": "V14_PROJECT_CREATED", "mode": modes.normalize(mode)})
    return {**result, "abs_path": str(target), "mode": modes.normalize(mode)}


# --------------------------------------------------------------------------
# 导入外部工程
# --------------------------------------------------------------------------
def _detect_goal(source: Path) -> str:
    for name, reader in (("README.md", _read_text_goal), ("readme.md", _read_text_goal),
                         ("pyproject.toml", _read_pyproject_goal),
                         ("package.json", _read_package_goal)):
        path = source / name
        if path.is_file():
            text = reader(path)
            if text:
                return text
    return "导入既有工程 %s，先做事实清点与可运行性核验。" % source.name


def _read_text_goal(path: Path) -> str:
    try:
        lines = [ln.strip() for ln in path.read_text(encoding="utf-8", errors="replace").splitlines()]
    except OSError:
        return ""
    body = [ln.lstrip("# ") for ln in lines if ln.strip() and not ln.startswith("!")][:6]
    return " ".join(body)[:300]


def _read_pyproject_goal(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in text.splitlines():
        if line.strip().startswith("description"):
            return line.split("=", 1)[-1].strip().strip('"').strip("'")[:300]
    return ""


def _read_package_goal(path: Path) -> str:
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    return str(doc.get("description") or "")[:300]


def _scan(source: Path) -> dict:
    files, total = 0, 0
    for root, dirs, names in os.walk(source):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in names:
            files += 1
            try:
                total += (Path(root, name)).stat().st_size
            except OSError:
                pass
        if files > MAX_FILES or total > MAX_BYTES:
            break
    return {"files": files, "bytes": total, "too_big": files > MAX_FILES or total > MAX_BYTES}


def import_external(source, display_name: str = "", goal: str | None = None,
                    mode: str = "copy", folder: str | None = None,
                    with_git: bool = False) -> dict:
    source = Path(source).expanduser().resolve()
    if not source.is_dir():
        raise FileNotFoundError("外部工程目录不存在: %s" % source)
    if (source / STATE_NAME / "state.json").is_file():
        wb = _workbench()
        info = wb.register_project(source, display_name or source.name, goal or "")
        return {**info, "abs_path": str(source), "already_initialized": True, "mode": "register"}

    scan = _scan(source)
    if scan["too_big"]:
        raise ValueError("外部工程过大（%s 个文件 / %.1f MB），为避免误拷贝已拒绝；请手动挑选子目录。"
                         % (scan["files"], scan["bytes"] / 1024 / 1024))

    name = str(folder or "").strip() or ("imp_" + source.name.replace(" ", "_")[:20])
    if any(ch in name for ch in "\\/:*?\"<>|"):
        raise ValueError("folder 只能是单层目录名")
    goal_text = str(goal or "").strip() or _detect_goal(source)

    if mode == "link":
        target = source
        core.project_init(target, goal_text)
        imported_into = target
        copy_note = "就地初始化（未复制文件）"
    else:
        target = (_runtime.projects_root() / name).resolve()
        if target.exists():
            target = (_runtime.projects_root() / (name + "_" + datetime.now().strftime("%H%M%S"))).resolve()
        ignore = shutil.ignore_patterns(*[d for d in SKIP_DIRS if d != STATE_NAME])
        shutil.copytree(source, target, ignore=ignore, dirs_exist_ok=False)
        if with_git and (source / ".git").is_dir():
            try:
                shutil.copytree(source / ".git", target / ".git")
            except OSError:
                pass
        core.project_init(target, goal_text)
        imported_into = target
        copy_note = "已复制到 projects/%s（原目录未改动）" % target.name

    manifest = {
        "schema": "agenthub.v14.import-manifest/1",
        "source_project": str(source),
        "target": str(imported_into),
        "mode": mode,
        "source_state": "IMPORTED_BY_V14",
        "detected_goal": goal_text,
        "scan": scan,
        "note": copy_note,
        "imported_at": _now(),
        "files": _key_files(source),
    }
    (imported_into / "inputs").mkdir(parents=True, exist_ok=True)
    (imported_into / "inputs" / "import_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    state = core.load_state(imported_into)
    modes.apply_to_state(state, mode="balanced")
    core.save_state(imported_into, state)
    memory.remember(imported_into, "import",
                    "导入外部工程 %s（%s）" % (source, copy_note),
                    meta={"source": str(source), "files": scan["files"],
                          "bytes": scan["bytes"]})

    wb = _workbench()
    wb.register_project(imported_into, display_name or source.name, goal_text, None)
    core.append_event(imported_into, {"kind": "V14_PROJECT_IMPORTED", "source": str(source),
                                      "mode": mode})
    return {
        "path": _rel(imported_into),
        "abs_path": str(imported_into),
        "display_name": display_name or source.name,
        "goal": goal_text,
        "mode": mode,
        "scan": scan,
        "manifest": "inputs/import_manifest.json",
        "already_initialized": False,
    }


def _key_files(source: Path, limit: int = 60) -> list[dict]:
    """记录关键文件的哈希，供后续核验"导入的是不是同一批文件"。"""
    items = []
    for root, dirs, names in os.walk(source):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in sorted(names):
            path = Path(root, name)
            if path.suffix.lower() in {".py", ".md", ".json", ".toml", ".cfg", ".txt", ".ini", ".yml", ".yaml"}:
                try:
                    items.append({
                        "path": str(path.relative_to(source)).replace(os.sep, "/"),
                        "bytes": path.stat().st_size,
                        "sha256": core.sha256_file(path),
                    })
                except OSError:
                    continue
            if len(items) >= limit:
                return items
    return items


# --------------------------------------------------------------------------
# 并行任务管理
# --------------------------------------------------------------------------
def _parallel_doc() -> dict:
    try:
        doc = json.loads(PARALLEL_PATH.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        doc = {}
    doc.setdefault("max_concurrent_projects", 2)
    doc.setdefault("schema", "agenthub.v14.parallel/1")
    return doc


def _save_parallel(doc: dict) -> None:
    PARALLEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    PARALLEL_PATH.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def set_concurrency(value: int) -> dict:
    value = max(1, min(4, int(value)))
    doc = _parallel_doc()
    doc["max_concurrent_projects"] = value
    doc["updated_at"] = _now()
    _save_parallel(doc)
    return {"max_concurrent_projects": value}


def parallel_state() -> dict:
    wb = _workbench()
    doc = _parallel_doc()
    runs = []
    for item in (wb._processes().get("runs") or []):  # 只读复用面板进程记录
        alive = wb._pid_alive(int(item.get("pid") or 0), item.get("started_at"))
        if not alive:
            continue
        project = _runtime.resolve(item.get("project") or "")
        mode = "balanced"
        try:
            state = core.load_state(project)
            mode = modes.state_mode(state)
        except (OSError, FileNotFoundError, ValueError):
            pass
        runs.append({"run_id": item.get("run_id"), "project": item.get("project"),
                     "pid": item.get("pid"), "mode": mode,
                     "mode_label": modes.get(mode)["label"],
                     "started_at": item.get("started_at")})
    return {"schema": "agenthub.v14.parallel/1",
            "max_concurrent_projects": doc["max_concurrent_projects"],
            "running": runs, "running_count": len(runs),
            "can_start_more": len(runs) < doc["max_concurrent_projects"],
            "note": "并行度限制只作用于面板启动的项目运行；单个项目内部并行由执行模式的 max_parallel 决定。"}


def assert_can_start(project) -> dict:
    state = parallel_state()
    if not state["can_start_more"]:
        raise ValueError("已达到并行项目上限（%d）。请等待现有运行结束或调高上限。"
                         % state["max_concurrent_projects"])
    return state


# --------------------------------------------------------------------------
# 启动一次真实运行（后台子进程，日志与状态都留痕）
# --------------------------------------------------------------------------
def start_run(project, mode: str = "", repair_rounds: int | None = None,
              session_id: str = "") -> dict:
    import subprocess
    import sys

    project = Path(project).expanduser().resolve()
    wb = _workbench()
    current = wb.process_status(project)
    if current.get("running"):
        raise ValueError("该项目已有运行进程（PID %s），请先等待或停止。" % current.get("pid"))
    assert_can_start(project)

    state = core.load_state(project)
    if any(s.get("status") == "RUNNING" for s in state.get("steps") or []):
        raise ValueError("state.json 显示仍有 RUNNING 步骤；先 stop 或等待其结束")

    log_dir = project / STATE_NAME / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = log_dir / ("v14_run_%s.log" % stamp)
    cmd = [sys.executable, "-B", "-X", "utf8", str(WORKSPACE / "personal" / "cli.py"),
           "--project", str(project), "execute"]
    if mode:
        cmd += ["--mode", mode]
    if repair_rounds is not None:
        cmd += ["--repair", str(int(repair_rounds))]
    if session_id:
        cmd += ["--session", session_id]
    env = {**os.environ, "PYTHONPATH": str(WORKSPACE), "PYTHONIOENCODING": "utf-8"}
    creation = 0
    if os.name == "nt":
        creation = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    with log_path.open("a", encoding="utf-8") as handle:
        proc = subprocess.Popen(cmd, cwd=str(WORKSPACE), stdout=handle, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, env=env, creationflags=creation)
    run_id = "v14_" + stamp
    doc = wb._processes()
    doc["runs"].append({"run_id": run_id, "project": _rel(project), "pid": proc.pid,
                        "log": str(log_path.relative_to(project)).replace(os.sep, "/"),
                        "started_at": _now(), "returncode": None, "mode": modes.normalize(mode or "balanced")})
    doc["runs"] = doc["runs"][-40:]
    wb._write_json(wb.PROCESS_PATH, doc)
    core.append_event(project, {"kind": "V14_RUN_STARTED", "pid": proc.pid, "run_id": run_id,
                                "mode": modes.normalize(mode or "balanced"),
                                "log": str(log_path)})
    return {"run_id": run_id, "pid": proc.pid,
            "log": str(log_path.relative_to(project)).replace(os.sep, "/"),
            "mode": modes.normalize(mode or "balanced")}
