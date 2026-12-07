# -*- coding: utf-8 -*-
"""HTTP surface of the usability layer.

The server imports this module lazily; if it is missing the console keeps
working exactly as before.  Paths:

    GET  /api/l05/ux/overview?project=...
    GET  /api/l05/ux/doctor
    GET  /api/l05/ux/report?project=...
    POST /api/l05/ux/action   {"action": "cost-mode", "enabled": true}

There is deliberately no action that approves a task, grants a budget or
touches an approval record; such requests are refused with a code the page can
show, so a UI bug cannot become an authorization bypass.
"""
from __future__ import annotations

from . import cost, doctor, identity, lifecycle, paths, report, views

SCHEMA = "agenthub.ux.api/1"

GET_ROUTES = {
    "/api/l05/ux/overview": "overview",
    "/api/l05/ux/doctor": "doctor",
    "/api/l05/ux/report": "report",
    "/api/l05/ux/ping": "ping",
    "/api/l06/context/overview": "context_overview",
}

ALLOWED_ACTIONS = {"cost-mode", "restart", "stop", "open", "open-workspace",
                   "project-create", "project-import"}
FORBIDDEN = ("approve", "approval", "budget", "grant", "authorize", "permission")


class Refused(Exception):
    def __init__(self, message: str, code: str = "UX_FORBIDDEN"):
        super().__init__(message)
        self.code = code
        self.payload = {"schema": SCHEMA, "ok": False, "code": code,
                        "error": message,
                        "rule": "面板不提供审批、预算或授权入口；这些动作只在本地命令行完成。"}


def ping() -> dict:
    return {"schema": SCHEMA, "ok": True, "version": identity.identity()["version"],
            "at": identity.now()}


def overview(project: str | None = None) -> dict:
    return views.overview(project)


def doctor_view() -> dict:
    return doctor.run()


def report_view(project: str | None = None, save: bool = True) -> dict:
    if not project:
        raise Refused("需要 project（先选择一个项目）", "UX_NO_PROJECT")
    try:
        doc = report.write(project) if save else report.build(project)
    except FileNotFoundError as exc:
        raise Refused(str(exc), "UX_PROJECT_MISSING")
    return {"schema": SCHEMA, "ok": True, "report": doc}


def context_overview(project: str | None = None) -> dict:
    """Read-only S06 engineering context panel (no action endpoints)."""
    if not project:
        raise Refused("需要 project（先选择一个项目）", "UX_NO_PROJECT")
    import sys
    from pathlib import Path
    app_root = Path(__file__).resolve().parents[1]
    if str(app_root) not in sys.path:
        sys.path.insert(0, str(app_root))
    real_root = None
    display_name = ""
    s03_id = ""
    try:
        from agenthub_integration import project_bridge
        row = project_bridge.find_project(project)
        if row:
            s03_id = str(row.get("project_id") or "")
            real_root = Path(row["path"])
            display_name = str(row.get("display_name") or s03_id)
    except Exception:  # noqa: BLE001
        pass
    if real_root is None:
        try:
            from agenthub_project_identity import Resolver
            rec = Resolver().resolve(project, allow_unregistered_path=False)
            if rec and rec.get("registered", True) is not False and rec.get("state_root"):
                real_root = Path(rec["state_root"])
                display_name = str(rec.get("display_name") or rec.get("project_id") or project)
        except Exception:  # noqa: BLE001
            pass
    if real_root is None or not real_root.is_dir():
        raise Refused("项目未登记或目录不存在：%s" % project, "UX_PROJECT_UNREGISTERED")
    if s03_id:
        from agenthub_projects import grants as s03_grants
        access = s03_grants.check_access(s03_id, need="read")
        if not access.get("allowed"):
            raise Refused(access.get("reason", "S03 授权无效"),
                          access.get("code", "S03_GRANT_REVOKED"))
    try:
        from agenthub_context import ContextService
    except Exception as exc:  # noqa: BLE001 - absent module must not break the console
        return {"schema": SCHEMA, "ok": True, "available": False,
                "reason": "agenthub_context 未安装：%s" % exc}
    from agenthub_data_root import resolve
    store_root = (resolve("context", app_root_override=app_root) / "context").resolve()
    service = ContextService.open(real_root, name=display_name, store_root=store_root)
    if not service.store.snapshot_file.exists():
        service.refresh()
    panel = service.panel()
    panel["store"] = {"dir": str(service.store.dir), "root": str(service.store.store_root)}
    return {"schema": SCHEMA, "ok": True, "available": True,
            "panel": panel}


def _is_forbidden(name: str) -> bool:
    text = str(name or "").lower()
    return any(token in text for token in FORBIDDEN)


def action(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise Refused("请求体必须是 JSON 对象", "UX_BAD_REQUEST")
    name = str(payload.get("action") or "").strip()
    if _is_forbidden(name):
        raise Refused("动作 %r 被拒绝：审批/预算/授权只能在本机命令行完成" % name, "UX_FORBIDDEN")
    if name not in ALLOWED_ACTIONS:
        raise Refused("未知动作 %r；可用：%s" % (name, ", ".join(sorted(ALLOWED_ACTIONS))),
                      "UX_UNKNOWN_ACTION")

    if name == "cost-mode":
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise Refused("cost-mode 需要布尔 enabled", "UX_BAD_REQUEST")
        result = cost.set_enabled(enabled, payload.get("mode"))
        return {"schema": SCHEMA, "action": name, **result}

    if name in ("restart", "stop"):
        result = lifecycle.schedule(name)
        result.update({"schema": SCHEMA, "action": name})
        return result

    if name == "open":
        view = str(payload.get("view") or "start")
        if view not in ("start", "home", "tasks", "workspace", "cost", "settings"):
            raise Refused("未知视图 %r" % view, "UX_BAD_REQUEST")
        ok = lifecycle.open_page(view)
        return {"schema": SCHEMA, "action": name, "ok": ok, "view": view,
                "message": "已打开" if ok else "无法自动打开浏览器，请手动访问 %s" % paths.panel_url()}

    if name == "open-workspace":
        result = lifecycle.open_workspace_window()
        result.update({"schema": SCHEMA, "action": name})
        return result

    if name == "project-create":
        from . import projects
        goal = str(payload.get("goal") or "").strip()[:400]
        if not goal:
            raise Refused("先写一句目标，再创建项目", "UX_BAD_REQUEST")
        result = projects.create(goal, str(payload.get("name") or "")[:60])
        result.update({"schema": SCHEMA, "action": name})
        return result

    if name == "project-import":
        from . import projects
        source = str(payload.get("path") or "").strip()
        mode = str(payload.get("mode") or "copy")
        if not source:
            raise Refused("需要选择要导入的目录", "UX_BAD_REQUEST")
        if mode not in ("copy", "link", "register"):
            raise Refused("mode 只接受 copy / link / register", "UX_BAD_REQUEST")
        result = projects.import_folder(source, str(payload.get("name") or ""),
                                        str(payload.get("goal") or ""), mode)
        result.update({"schema": SCHEMA, "action": name})
        return result

    raise Refused("未实现的动作 %r" % name, "UX_UNKNOWN_ACTION")


def handle_get(path: str, params: dict | None = None):
    """Return (status, payload) or None when the path is not ours."""
    handler = GET_ROUTES.get(path)
    if not handler:
        return None
    params = params or {}
    try:
        if handler == "overview":
            return 200, overview(params.get("project") or None)
        if handler == "doctor":
            return 200, doctor_view()
        if handler == "context_overview":
            return 200, context_overview(params.get("project") or None)
        if handler == "report":
            return 200, report_view(params.get("project") or None,
                                    save=str(params.get("save", "1")) not in ("0", "false"))
        if handler == "ping":
            return 200, ping()
    except Refused as exc:
        return 403, exc.payload
    except Exception as exc:  # noqa: BLE001 - the page shows the error instead of dying
        return 500, {"schema": SCHEMA, "ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    return None


def handle_post(path: str, payload: dict):
    if path != "/api/l05/ux/action":
        return None
    try:
        return 200, action(payload)
    except Refused as exc:
        return 403, exc.payload
    except Exception as exc:  # noqa: BLE001
        return 500, {"schema": SCHEMA, "ok": False,
                     "error": "%s: %s" % (type(exc).__name__, exc)}
