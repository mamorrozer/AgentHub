# -*- coding: utf-8 -*-
"""Project list, creation and import guidance.

Creation and import call the *existing* core entry points
(``personal.workbench.create_project`` / ``personal.v14.projects.import_external``);
this module does not invent a second project format.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import paths

SCHEMA = "agenthub.ux.projects/1"
STATE_DIR = ".agenthub_personal"


def _state(project: Path) -> dict:
    try:
        doc = json.loads((project / STATE_DIR / "state.json").read_text(encoding="utf-8-sig"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def _steps_summary(state: dict) -> dict:
    steps = state.get("steps") or []
    counts = {"total": len(steps), "done": 0, "failed": 0, "running": 0, "pending": 0}
    for step in steps:
        status = str(step.get("status") or "").upper()
        if status in ("DONE", "SUCCEEDED", "COMPLETED"):
            counts["done"] += 1
        elif status in ("FAILED", "BLOCKED", "ERROR"):
            counts["failed"] += 1
        elif status in ("RUNNING", "EXECUTING", "STARTED"):
            counts["running"] += 1
        else:
            counts["pending"] += 1
    return counts


def _normalized_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _project_item(proj_path: Path, *, name: str = "", goal: str = "",
                  kind: str = "projects", item_id: str | None = None) -> dict:
    state = _state(proj_path)
    return {
        "name": name or proj_path.name,
        "id": item_id or ("projects/" + proj_path.name),
        "path": str(proj_path),
        "goal": (goal or state.get("goal") or "")[:160],
        "mode": state.get("mode") or (state.get("v14") or {}).get("mode") or "",
        "updated_at": state.get("updated_at") or "",
        "created_at": state.get("created_at") or "",
        "steps": _steps_summary(state),
        "kind": kind,
        "initialized": True,
    }


def list_projects(limit: int = 40) -> list[dict]:
    root = paths.projects_root()
    items = []
    seen = set()
    if root.is_dir():
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            state_path = child / STATE_DIR / "state.json"
            if not state_path.is_file():
                continue
            seen.add(_normalized_key(child))
            items.append(_project_item(child))
    try:
        from personal import workbench  # type: ignore
        wb_doc = workbench.list_projects()
        for entry in wb_doc.get("projects") or []:
            raw_path = str(entry.get("path") or "").strip()
            if not raw_path:
                continue
            candidate = Path(raw_path)
            if not candidate.is_absolute():
                candidate = (paths.data_root() / candidate).resolve()
            else:
                candidate = candidate.resolve()
            if not (candidate / STATE_DIR / "state.json").is_file():
                continue
            key = _normalized_key(candidate)
            if key in seen:
                continue
            seen.add(key)
            items.append(_project_item(
                candidate,
                name=str(entry.get("display_name") or candidate.name),
                goal=str(entry.get("goal") or ""),
                kind=str(entry.get("kind") or "external"),
                item_id=str(entry.get("project_id") or entry.get("path") or candidate.name),
            ))
    except Exception:  # noqa: BLE001 - external list must remain optional
        pass
    items.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
    return items[:limit]


def resolve(project: str) -> Path:
    """Accept an absolute path, a folder name, a linked display name, or ``projects/<name>``."""
    text = str(project or "").strip()
    if text.startswith("projects/"):
        text = text[len("projects/"):]
    candidate = Path(text).expanduser()
    if candidate.is_absolute():
        resolved = candidate.resolve()
        if (resolved / STATE_DIR / "state.json").is_file():
            return resolved
    direct = (paths.data_root() / "projects" / text).resolve()
    if (direct / STATE_DIR / "state.json").is_file():
        return direct
    for item in list_projects(limit=200):
        if text in (item.get("name"), item.get("id"), item.get("path")):
            found = Path(item["path"]).resolve()
            if (found / STATE_DIR / "state.json").is_file():
                return found
    raise FileNotFoundError("项目未初始化或不存在：%s" % text)


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", text.strip())
    return cleaned[:24] or "project"


def create(goal: str, name: str = "", folder: str = "") -> dict:
    goal = (goal or "").strip()
    if not goal:
        return {"ok": False, "error": "先写一句目标（要交付什么），再创建项目"}
    name = (name or goal)[:40]
    try:
        from personal import workbench  # type: ignore
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "核心 workbench 不可用：%s" % exc,
                "fix": "确认 personal/ 完整；或运行 agenthub.cmd doctor"}
    try:
        info = workbench.create_project(name, goal, None, folder or ("proj_" + _slug(name)))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc),
                "fix": "换一个目录名；或在首页用“导入已有项目”"}
    return {"ok": True, "project": info, "message": "项目已创建",
            "next": ["在首页写目标 → 生成计划", "先跑一次本地任务，再连在线客户端"]}


def import_folder(source: str, name: str = "", goal: str = "", mode: str = "copy") -> dict:
    source = (source or "").strip()
    if not source:
        return {"ok": False, "error": "需要选择要导入的文件夹"}
    if mode not in ("copy", "link", "register"):
        return {"ok": False, "error": "mode 只接受 copy / link / register"}
    try:
        from personal.v14 import projects as v14_projects  # type: ignore
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "导入模块不可用：%s" % exc,
                "fix": "确认 personal/v14/projects.py 存在"}
    try:
        info = v14_projects.import_external(Path(source), name or "", goal or None,
                                            mode=mode)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc),
                "fix": "目录过大时先挑选子目录；已有项目用 register 方式"}
    return {"ok": True, "project": info, "message": "已导入（%s）" % mode}


GUIDE = {
    "create": {
        "title": "新建项目",
        "steps": [
            "写一句要交付的目标（例如“修复定价折扣顺序并补一张回归用例”）",
            "选择存放目录名（单层英文/中文均可，无需手写路径）",
            "创建后在首页生成计划；先用本地模式跑一步验证环境",
        ],
        "commands": [
            "agenthub.cmd new \"目标一句话\"",
        ],
        "detail": "项目落在数据根的 projects/ 下；后续所有状态都在项目自己的 .agenthub_personal",
    },
    "import": {
        "title": "导入已有项目",
        "steps": [
            "选择已有代码目录",
            "copy = 复制进工作区（默认，安全）；link = 原地登记（不复制）",
            "导入后先在首页做一次只读计划，确认它能识别结构",
        ],
        "commands": [
            "agenthub.cmd import D:\\path\\to\\repo --mode link",
        ],
        "detail": ("超过体积上限的目录会被拒绝导入（避免误拷贝）；"
                   "已有 .agenthub_personal 的项目直接登记，不覆盖"),
    },
}


def summary(project: str | None = None) -> dict:
    items = list_projects()
    current = None
    if project:
        for item in items:
            if project in (item["path"], item["name"], item.get("id")):
                current = item
                break
    return {
        "schema": SCHEMA,
        "root": str(paths.projects_root()),
        "count": len(items),
        "items": items,
        "current": current,
        "guide": GUIDE,
        "note": ("项目是唯一的工作单元；换项目不会删数据，"
                 "更新程序也不会动 projects/ 下的内容。"),
    }
