"""AgentHub V1.4 · 项目会话与跨会话恢复。

一个"会话"是用户对某个项目的一次连续对话（目标 → 计划 → 修改 → 执行 → 结论）。
会话写在项目自己的 `.agenthub_personal/sessions/` 下，所以项目搬走后会话跟着走；
面板/CLI 重启后再打开同一个项目，就能从最新会话继续，而不是从零开始。

会话里只保存"对话与决策"，任务状态仍然只来自 state.json；恢复时两者一起读，
避免出现第二份任务状态。
"""

from __future__ import annotations

import json
import os
import random
import string
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = "agenthub.v14.session/1"
STATE_NAME = ".agenthub_personal"
MAX_MESSAGES = 400


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sessions_dir(project) -> Path:
    return Path(project).resolve() / STATE_NAME / "sessions"


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _suffix(n: int = 4) -> str:
    return "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(n))


def _path(project, session_id: str) -> Path:
    return sessions_dir(project) / ("%s.json" % session_id)


def create(project, title: str = "", mode: str = "balanced") -> dict:
    project = Path(project).resolve()
    sessions_dir(project).mkdir(parents=True, exist_ok=True)
    sid = "SES-%s-%s" % (_stamp(), _suffix())
    doc = {
        "schema": SCHEMA,
        "id": sid,
        "project": str(project),
        "title": str(title or "").strip()[:200],
        "mode": mode,
        "created_at": _now(),
        "updated_at": _now(),
        "status": "OPEN",
        "messages": [],
        "runs": [],
        "draft_id": "",
    }
    _write(project, doc)
    return doc


def _write(project, doc: dict) -> None:
    path = _path(project, doc["id"])
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(path))


def append(project, session_id: str, role: str, text: str, kind: str = "chat",
           meta: dict | None = None) -> dict:
    project = Path(project).resolve()
    doc = load(project, session_id)
    doc.setdefault("messages", []).append({
        "role": str(role or "agent"),
        "kind": str(kind or "chat"),
        "text": str(text or "")[:6000],
        "meta": meta or {},
        "at": _now(),
    })
    doc["messages"] = doc["messages"][-MAX_MESSAGES:]
    doc["updated_at"] = _now()
    if meta and meta.get("mode"):
        doc["mode"] = meta["mode"]
    if meta and meta.get("draft_id"):
        doc["draft_id"] = meta["draft_id"]
    if meta and meta.get("run_id"):
        doc.setdefault("runs", []).append(meta["run_id"])
    _write(project, doc)
    return doc


def load(project, session_id: str) -> dict:
    path = _path(project, session_id)
    if not path.is_file():
        raise FileNotFoundError("会话不存在: %s" % session_id)
    return json.loads(path.read_text(encoding="utf-8-sig"))


def list_sessions(project, limit: int = 20) -> dict:
    root = sessions_dir(project)
    items = []
    if root.is_dir():
        for path in sorted(root.glob("SES-*.json")):
            try:
                doc = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            last = (doc.get("messages") or [{}])[-1]
            items.append({
                "id": doc.get("id"),
                "title": doc.get("title") or "未命名会话",
                "mode": doc.get("mode"),
                "status": doc.get("status"),
                "created_at": doc.get("created_at"),
                "updated_at": doc.get("updated_at"),
                "message_count": len(doc.get("messages") or []),
                "run_count": len(doc.get("runs") or []),
                "last_text": str(last.get("text") or "")[:120],
                "draft_id": doc.get("draft_id"),
            })
    items.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
    return {"schema": SCHEMA, "sessions": items[:limit], "total": len(items)}


def latest(project) -> dict | None:
    listed = list_sessions(project, limit=1)
    if not listed["sessions"]:
        return None
    try:
        return load(project, listed["sessions"][0]["id"])
    except FileNotFoundError:
        return None


def close(project, session_id: str, status: str = "CLOSED") -> dict:
    doc = load(project, session_id)
    doc["status"] = status
    doc["updated_at"] = _now()
    _write(project, doc)
    return doc


def resume(project) -> dict:
    """跨会话恢复：返回最新会话 + 未应用的草稿 + 当前任务摘要。"""
    project = Path(project).resolve()
    last = latest(project)
    draft = None
    draft_path = project / STATE_NAME / "plan" / "draft.json"
    if draft_path.is_file():
        try:
            draft = json.loads(draft_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            draft = None
    state_path = project / STATE_NAME / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8-sig")) if state_path.is_file() else {}
    steps = state.get("steps") or []
    return {
        "schema": "agenthub.v14.resume/1",
        "project": str(project),
        "session": last,
        "draft": ({"id": draft.get("id"), "goal": draft.get("goal"),
                   "mode": draft.get("mode"), "revision": draft.get("revision"),
                   "step_count": len(draft.get("steps") or []),
                   "applied": draft.get("applied", False)} if draft else None),
        "state": {
            "goal": state.get("goal", ""),
            "steps": len(steps),
            "completed": sum(1 for s in steps if s.get("status") == "COMPLETED"),
            "failed": sum(1 for s in steps if s.get("status") in ("FAILED", "BLOCKED", "UNCERTAIN")),
            "running": sum(1 for s in steps if s.get("status") == "RUNNING"),
            "updated_at": state.get("updated_at", ""),
        },
        "can_resume": bool(last or draft),
        "note": "恢复只读取 state.json 与会话文件；不会自动重放任何失败步骤。",
    }
