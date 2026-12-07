# -*- coding: utf-8 -*-
"""L05 gateway plumbing: one core import, redaction, settings, audit, envelope.

There is no ``app/agenthub_core`` in this tree.  ``CORE_DIR`` is resolved to the
single J05 release checkout and imported read-only.
"""
from __future__ import annotations

import getpass
import json
import os
import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import l05_paths

_LOCK = threading.RLock()
_MODULES = None


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def current_user() -> str:
    """The real OS account running this process; never a request field."""
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001
        return str(os.environ.get("USERNAME") or os.environ.get("USER") or "owner")


@contextmanager
def process_lock(path):
    """Cross-process exclusive lock used by the manual approval ledger."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt
            import time
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"L")
                handle.flush()
            deadline = time.monotonic() + 30
            while True:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                    locked = True
                    break
                except OSError as exc:
                    # Windows reports lock contention as EACCES (13) or EDEADLK
                    # (36); LK_LOCK itself retries ten times, but under a fast
                    # second process it can surface EACCES before the retry.
                    if getattr(exc, "errno", None) not in (11, 13, 36):
                        raise
                    if time.monotonic() > deadline:
                        raise TimeoutError("审批账本锁等待超时")
                    time.sleep(0.05)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            locked = True
        yield
    finally:
        try:
            if locked:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def init_core():
    """Import the one AgentHub core exactly once, with an isolated data root."""
    global _MODULES
    if _MODULES is not None:
        return _MODULES
    core = l05_paths.core_dir()
    if not (core / "personal" / "workbench.py").is_file():
        raise RuntimeError("未找到唯一 AgentHub Core：%s" % core)
    if str(os.environ.get("AGENTHUB_DATA_ROOT_MODE") or "").strip().lower() != "test":
        os.environ["AGENTHUB_DATA_DIR"] = str(l05_paths.ensure_dirs())
    else:
        l05_paths.ensure_dirs()
    for path in (str(core), str(core / "personal" / "panel")):
        if path not in sys.path:
            sys.path.insert(0, path)
    from personal import authorization, quota, routing, templates, workbench  # noqa: F401
    from personal.v14 import dashboard, memory, modes, planner, projects, sessions, tools  # noqa: F401
    from personal.panel import task_store  # noqa: F401
    import client_catalog  # noqa: F401

    _MODULES = {
        "authorization": authorization, "quota": quota, "routing": routing,
        "templates": templates, "workbench": workbench, "dashboard": dashboard,
        "memory": memory, "modes": modes, "planner": planner, "projects": projects,
        "sessions": sessions, "tools": tools, "task_store": task_store,
        "client_catalog": client_catalog,
    }
    return _MODULES


def mod(name: str):
    return init_core()[name]


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def write_json(path, payload) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
                   encoding="utf-8")
    tmp.replace(path)


DEFAULT_SETTINGS = {
    "schema": "agenthub.l05.settings/1",
    "ui_mode": "basic",
    "default_view": "home",
    "updated_at": "",
    "note": "只控制 L05 界面密度；不改变核心授权、预算、调度或账本。",
}


def load_settings() -> dict:
    doc = read_json(l05_paths.settings_path(), {})
    merged = dict(DEFAULT_SETTINGS)
    if isinstance(doc, dict):
        merged.update({k: doc[k] for k in DEFAULT_SETTINGS if k in doc})
    return merged


def save_settings(patch: dict) -> dict:
    current = load_settings()
    for key in ("ui_mode", "default_view"):
        if key in patch and str(patch[key]).strip():
            current[key] = str(patch[key]).strip()
    if current["ui_mode"] not in ("basic", "advanced"):
        raise ValueError("ui_mode 只能是 basic 或 advanced")
    current["updated_at"] = now_iso()
    write_json(l05_paths.settings_path(), current)
    return current


def audit(action: str, target: str, result: str = "ok", detail: dict | None = None,
          actor: str = "l05-panel") -> None:
    line = {
        "at": now_iso(), "actor": actor, "action": str(action),
        "target": redact(str(target)), "result": str(result),
        "detail": detail or {},
    }
    try:
        with l05_paths.audit_path().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass


def read_audit(limit: int = 40) -> list:
    path = l05_paths.audit_path()
    if not path.is_file():
        return []
    lines = []
    try:
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                lines.append(json.loads(raw))
            except ValueError:
                continue
    except OSError:
        return []
    return lines[-limit:][::-1]


def redact(value) -> str:
    text = str(value or "")
    replacements = [
        (str(l05_paths.data_dir()), "<L05_DATA>"),
        (str(l05_paths.L05_ROOT), "<L05>"),
        (str(l05_paths.core_dir()), "<CORE>"),
        (str(Path.home()), "<USER_HOME>"),
    ]
    for needle, token in replacements:
        if needle and needle in text:
            text = text.replace(needle, token)
    for marker in ("C:\\Users\\", "D:\\AgentHub\\"):  # portability:ignore: redaction markers of the local-path scrubber
        if marker in text:
            text = "<LOCAL_PATH>"
    return text


def redact_obj(value):
    if isinstance(value, dict):
        return {str(key): redact_obj(val) for key, val in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_obj(item) for item in value]
    if isinstance(value, str):
        return redact(value)
    return value


def envelope(view: str, mode: str, data_state: str, source: dict, summary: dict,
             blocks: dict, capabilities: list | None = None,
             limitations: list | None = None, actions: list | None = None,
             provenance: dict | None = None) -> dict:
    return {
        "schema": "agenthub.l05.view/1",
        "view": view,
        "mode": mode,
        "data_state": data_state,
        "generated_at": now_iso(),
        "source": source,
        "summary": summary or {},
        "blocks": blocks or {},
        "capabilities": capabilities or [],
        "limitations": limitations or [],
        "actions": actions or [],
        "provenance": provenance or {"mode": mode, "live": [], "estimated": [],
                                     "fixture": mode == "fixture", "unavailable": []},
    }


def unavailable_block(reason: str, code: str = "UNAVAILABLE") -> dict:
    return {"state": "unavailable", "code": code, "reason": reason}


def capability(cid: str, label: str, state: str, reason: str, evidence: str = "") -> dict:
    return {"id": cid, "label": label, "state": state, "reason": reason, "evidence": evidence}


def provenance(mode: str = "live", live=None, estimated=None, unavailable=None,
               fixture: bool = False) -> dict:
    return {"mode": mode, "live": list(live or []), "estimated": list(estimated or []),
            "fixture": bool(fixture), "unavailable": list(unavailable or [])}
