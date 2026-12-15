"""客体应用白名单：只展示、不扩权。

白名单来源与 L02 Guest Agent 启动时读取的 ``guest_apps.json`` 完全一致；
本模块不新增任何应用，也不提供「临时放行」接口。
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any


def _load_json(path: str) -> dict:
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def load_apps(apps_path: str = "", config: dict | None = None) -> list[dict]:
    doc = _load_json(apps_path)
    apps = doc.get("apps")
    if not isinstance(apps, list):
        apps = list((config or {}).get("guest_apps") or [])
    return [dict(item) for item in apps if isinstance(item, dict)]


def allowlist_digest(apps: list[dict]) -> str:
    canonical = json.dumps(apps, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def decorate(apps: list[dict], windows: list[dict] | None = None,
             *, require_approval: bool = True) -> list[dict]:
    windows = list(windows or [])
    items = []
    for app in apps:
        app_id = str(app.get("app_id") or "")
        title = str(app.get("title") or app.get("title_prefix") or "")
        matched = [w for w in windows
                   if str(w.get("app_id") or "") == app_id
                   or (title and str(w.get("title") or "").startswith(title))]
        launch = app.get("launch")
        items.append({
            "app_id": app_id,
            "title": title,
            "exe": app.get("exe"),
            "class": app.get("class") or app.get("class_prefix"),
            "allowlisted": True,
            "launch_supported": bool(isinstance(launch, dict) or app.get("exe")),
            "launch_requires_approval": bool(require_approval),
            "running": bool(matched),
            "window_count": len(matched),
            "test_surface": bool(app.get("test_surface")),
            "kind": "test_surface" if app.get("test_surface") else "app",
        })
    return items


def launch_plan(app_id: str, apps: list[dict], *,
                require_approval: bool = True) -> dict[str, Any]:
    app = next((a for a in apps if str(a.get("app_id")) == str(app_id)), None)
    if not app:
        return {"ok": False, "code": "APP_NOT_ALLOWLISTED",
                "detail": "app_id 不在白名单：%s" % app_id}
    if not (isinstance(app.get("launch"), dict) or app.get("exe")):
        return {"ok": False, "code": "APP_NO_LAUNCHER",
                "detail": "该白名单条目没有可执行启动方式"}
    return {"ok": True, "app_id": app_id, "approval_action": "guest.app.launch",
            "requires_approval": bool(require_approval),
            "scope": "exec.app",
            "note": "启动仍由 Guest Agent 的 launch_allowed_app 执行；本工作台不直接起进程"}
