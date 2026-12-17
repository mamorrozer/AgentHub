# -*- coding: utf-8 -*-
"""Unified panel registry (the only L05 ↔ module join point).

Every module exposes ``handle_get(path, params) -> (status, doc) | None`` and
optionally ``handle_post``.  This registry:

* owns the API prefix table, so the console has one hook instead of one per
  module (S02/S03/S07 all asked to patch the same import block);
* normalises every response to ``{"ok", "data", "error", "code"}``;
* serves module pages from one map and never hands a module an authorisation
  path it did not already have.
"""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

from . import data_root

ROOT = Path(__file__).resolve().parents[2]
TESTING_DIR = ROOT / "src" / "testing_studio"
if TESTING_DIR.is_dir() and str(TESTING_DIR) not in sys.path:
    sys.path.insert(0, str(TESTING_DIR))

# Pages served by the unified console.  ``inject`` replaces the S03 placeholder.
PAGES = {
    "task_center.html": {"file": ROOT / "ui" / "task_center.html", "inject": True},
    "testing.html": {"file": ROOT / "ui" / "testing.html", "inject": True},
    "projects": {"file": ROOT / "src" / "agenthub_projects" / "ui" / "projects.html", "inject": True},
    "projects.html": {"file": ROOT / "src" / "agenthub_projects" / "ui" / "projects.html", "inject": True},
    "projects.js": {"file": ROOT / "src" / "agenthub_projects" / "ui" / "projects.js", "inject": False},
    "projects.css": {"file": ROOT / "src" / "agenthub_projects" / "ui" / "projects.css", "inject": False},
    "devops.html": {"file": ROOT / "ui" / "devops" / "index.html", "inject": False},
    "devops.js": {"file": ROOT / "ui" / "devops" / "app.js", "inject": False},
    "devops.css": {"file": ROOT / "ui" / "devops" / "styles.css", "inject": False},
    "integration.html": {"file": ROOT / "ui" / "integration.html", "inject": False},
    # AE03 手工协作台：同一个面板服务器、同一套注入规则，多三个文件而已。
    # collab.html 走 inject=True，只为把 __L05_STATE_TOKEN__ 换成 meta 里的令牌，
    # 这样单独打开这一页也能拿到会话（不需要用户先回首页）。
    "collab.html": {"file": ROOT / "ui" / "collab.html", "inject": True},
    "collab.js": {"file": ROOT / "ui" / "collab.js", "inject": False},
    "collab.css": {"file": ROOT / "ui" / "collab.css", "inject": False},
}

# Prefix -> (module, attribute, path translation or None)
GET_ROUTES = [
    ("/api/taskcenter/", "agenthub_task_center.panel_api", "handle_get", None),
    ("/api/s03/", "agenthub_projects.api", "handle_get", None),
    ("/api/l05/testing/", "agenthub_testing.ui_api", "dispatch_get", "testing"),
    ("/api/l06/", "agenthub_ux.panel_api", "handle_get", None),
    # AE03：只读投影 + 三个需要人工确认的写入，全部在 agenthub_collab_ui.api
    ("/api/collab/", "agenthub_collab_ui.api", "handle_get", None),
]

POST_ROUTES = [
    ("/api/taskcenter/", "agenthub_task_center.panel_api", "handle_post", None),
    ("/api/s03/", "agenthub_projects.api", "handle_post", None),
    ("/api/l05/testing/", "agenthub_testing.ui_api", "dispatch_post", "testing"),
    # AE03：唯一写入口；审批/执行/合并/发布在这里一律 410 MANUAL_CLI_REQUIRED
    ("/api/collab/", "agenthub_collab_ui.api", "handle_post", None),
]


def _load(dotted: str):
    try:
        return importlib.import_module(dotted)
    except Exception:  # noqa: BLE001 - a missing module degrades, never crashes L05
        return None


def _error(status: int, code: str, message: str, data=None) -> dict:
    return {"ok": False, "data": data if data is not None else {}, "error": message,
            "code": code}


def _wrap(status: int, doc) -> dict:
    if status == 200:
        # Some module handlers already return the normalised envelope
        # (``dispatch_get``); never wrap it a second time or the UI reads
        # ``data.data`` and shows an empty page.
        if (isinstance(doc, dict) and "ok" in doc and "data" in doc
                and set(doc) <= {"ok", "data", "error", "code"}):
            return doc
        return {"ok": True, "data": doc, "error": None, "code": ""}
    message = ""
    code = ""
    if isinstance(doc, dict):
        message = str(doc.get("error") or doc.get("code") or "")
        code = str(doc.get("code") or "MODULE_REFUSED")
    return _error(status, code, message or "模块拒绝请求", doc)


def _fail(status: int, code: str, message: str, data=None):
    return status, _error(status, code, message, data)


def _call(module, attr: str, path: str, arg, translate):
    if module is None:
        return _fail(501, "MODULE_UNAVAILABLE", "模块未安装：%s" % path)
    handler = getattr(module, attr, None)
    if handler is None:
        return _fail(501, "MODULE_NO_HANDLER", "模块没有 %s" % attr)
    try:
        outcome = handler(path, arg)
    except Exception as exc:  # noqa: BLE001 - the console shows the error
        return _fail(500, "MODULE_EXCEPTION", "%s: %s" % (type(exc).__name__, exc))
    if outcome is None:
        return _fail(404, "UNKNOWN_API", "未知 API: %s" % path)
    status, doc = outcome
    return int(status), _wrap(int(status), doc)


def _translate(prefix: str, path: str, kind) -> str:
    if kind == "testing":
        return "/api/testing/" + path[len(prefix):]
    return path


def handle_get(path: str, params: dict):
    if path == "/api/v040/model":
        demo = str((params or {}).get("demo") or "").lower()
        if demo in ("1", "true", "yes"):
            return _fail(404, "V040_DEMO_DISABLED",
                         "开发 Harness / 合成样本不作为正式后端")
        from . import model
        try:
            doc = model.build((params or {}).get("project") or None)
        except Exception as exc:  # noqa: BLE001 - a broken section must show
            import traceback
            traceback.print_exc()
            return _fail(500, "V040_MODEL_ERROR", "%s: %s" % (type(exc).__name__, exc))
        return 200, {"ok": True, "data": doc, "error": None, "code": ""}
    if path == "/api/v04/identity":
        from . import identity
        return 200, {"ok": True, "data": identity.build(), "error": None, "code": ""}
    if path == "/api/v04/status":
        return 200, _status()
    if path == "/api/v04/devops/snapshot":
        from . import devops_bridge
        return devops_bridge.get()
    for prefix, dotted, attr, kind in GET_ROUTES:
        if path.startswith(prefix):
            module = _load(dotted)
            return _call(module, attr, _translate(prefix, path, kind), params, kind)
    return _fail(404, "UNKNOWN_API", "未知 API: %s" % path)


def handle_post(path: str, payload: dict):
    for prefix, dotted, attr, kind in POST_ROUTES:
        if path.startswith(prefix):
            module = _load(dotted)
            if module is None:
                return _fail(501, "MODULE_UNAVAILABLE", "模块未安装：%s" % path)
            handler = getattr(module, attr, None)
            if handler is None:
                return _fail(501, "MODULE_NO_HANDLER", "模块没有 %s" % attr)
            try:
                outcome = handler(_translate(prefix, path, kind), payload)
            except Exception as exc:  # noqa: BLE001
                return _fail(500, "MODULE_EXCEPTION",
                             "%s: %s" % (type(exc).__name__, exc))
            if outcome is None:
                return _fail(404, "UNKNOWN_API", "未知 API: %s" % path)
            status, doc = outcome
            return int(status), _wrap(int(status), doc)
    return _fail(404, "UNKNOWN_API", "未知写接口: %s（审批/执行仍只在本地 CLI）" % path)


def _status() -> dict:
    from . import identity
    modules = []
    for mid, meta in sorted(identity.COMPONENTS.items()):
        if meta["package"].startswith("modules."):
            parts = meta["package"].split(".")
            probe = ROOT.joinpath(*parts[:-1])
            available = probe.is_dir()
        else:
            probe = ROOT / meta["package"].split(".")[0]
            available = probe.is_dir()
        if meta["package"] == "agenthub_testing":
            probe = TESTING_DIR / "agenthub_testing"
            available = probe.is_dir()
        modules.append({"id": mid, "installed": bool(available),
                        "version": meta["version"]})
    from . import devops_bridge
    return {"ok": True, "error": None, "code": "", "data": {
        "schema": "agenthub.integration.status/1",
        "identity": identity.build(),
        "modules": modules,
        "devops_snapshot": devops_bridge.describe(),
        "pages": sorted(PAGES),
    }}


def page(rel: str):
    entry = PAGES.get(rel)
    if not entry:
        return None
    if not Path(entry["file"]).is_file():
        return None
    return entry
