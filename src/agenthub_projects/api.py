# -*- coding: utf-8 -*-
"""HTTP-facing API for the independent S03 project workbench.

The API can preview, import, revoke and exit.  It deliberately has **no**
approve/grant action: a write scope or read-scope activation requires the local
CLI ticket, exactly like the existing console policy.  A UI bug therefore cannot
become an authorization bypass.
"""
from __future__ import annotations

from . import LIMITATIONS, MODES, __version__, grants, k07, service
from .util import S03Error

SCHEMA = "agenthub.s03.api/1"
ALLOWED_ACTIONS = {
    "scan-preview", "import-plan", "import-apply", "grant-preview",
    "grant-revoke", "refresh", "exit", "detail", "list",
}
FORBIDDEN_EXACT = {"approve", "approval", "authorize", "permission", "budget",
                   "grant", "allow", "authorize-grant"}
FORBIDDEN_PREFIX = ("approve-", "authorize-", "permission-")


def _ok(payload: dict) -> dict:
    return {"schema": SCHEMA, "ok": True, **payload}


def _err(code: str, message: str, **detail) -> dict:
    return {"schema": SCHEMA, "ok": False, "code": code, "error": message,
            "detail": detail}


def _status_for(code: str) -> int:
    if code.startswith("E_PROJECT_NOT_FOUND") or code == "E_NOT_FOUND":
        return 404
    if code in ("E_PATH_ESCAPE", "E_SENSITIVE_WRITE", "E_WORKSPACE_OUTSIDE"):
        return 403
    if code == "LOCAL_APPROVAL_REQUIRED":
        return 403
    if code.startswith("E_GRANT") or code.startswith("K07_"):
        return 409
    return 400


def _raise_doc(exc: S03Error) -> tuple[int, dict]:
    detail = dict(exc.detail or {})
    doc = _err(exc.code, str(exc), **detail)
    return _status_for(exc.code), doc


# ---------------------------------------------------------------------------
# GET
# ---------------------------------------------------------------------------

def handle_get(path: str, params: dict | None = None):
    params = params or {}
    try:
        if path == "/api/s03/projects":
            return 200, _ok(service.list_projects())
        if path == "/api/s03/projects/health":
            return 200, _ok(service.health())
        if path == "/api/s03/projects/limitations":
            return 200, _ok({"version": __version__, "modes": list(MODES),
                             "limitations": LIMITATIONS,
                             "os_isolation": False})
        if path == "/api/s03/projects/detail":
            project_id = str(params.get("id") or "").strip()
            if not project_id:
                raise S03Error("需要 id", "E_BAD_REQUEST")
            include_timeline = str(params.get("timeline", "1")).lower() not in ("0", "false", "no")
            return 200, _ok(service.project_detail(project_id, include_timeline=include_timeline))
        if path == "/api/s03/projects/grants":
            project_id = str(params.get("id") or "").strip()
            return 200, _ok(grants.list_grants(project_id or None))
        if path == "/api/s03/projects/timeline":
            project_id = str(params.get("id") or "").strip()
            profile = service._profile(project_id)
            from . import timeline
            return 200, _ok(timeline.build(profile))
        if path == "/api/s03/projects/k07":
            return 200, _ok(k07.status())
    except S03Error as exc:
        return _raise_doc(exc)
    except Exception as exc:  # noqa: BLE001
        return 500, _err("INTERNAL", "%s: %s" % (type(exc).__name__, exc))
    return None


# ---------------------------------------------------------------------------
# POST
# ---------------------------------------------------------------------------

def _forbidden(name: str) -> bool:
    if name in ALLOWED_ACTIONS:
        return False
    return name in FORBIDDEN_EXACT or name.startswith(FORBIDDEN_PREFIX)


def handle_post(path: str, payload: dict):
    if path != "/api/s03/action":
        return None
    try:
        if not isinstance(payload, dict):
            raise S03Error("请求体必须是 JSON 对象", "E_BAD_REQUEST")
        action = str(payload.get("action") or "").strip()
        if not action:
            raise S03Error("缺少 action", "E_BAD_REQUEST")
        if _forbidden(action):
            raise S03Error(
                "动作 %r 被拒绝：授权/审批只能在真实终端执行本地 CLI" % action,
                "LOCAL_APPROVAL_REQUIRED",
                command="python -m agenthub_projects approve <ticket> --approver <name>")
        if action not in ALLOWED_ACTIONS:
            raise S03Error("未知动作: %s" % action, "E_UNKNOWN_ACTION",
                           allowed=sorted(ALLOWED_ACTIONS))
        if action == "list":
            return 200, _ok(service.list_projects())
        if action == "detail":
            return 200, _ok(service.project_detail(str(payload.get("project_id") or ""),
                                                   include_timeline=bool(payload.get("timeline", True)))
                            )
        if action == "scan-preview":
            source = str(payload.get("path") or "").strip()
            if not source:
                raise S03Error("需要 path", "E_BAD_REQUEST")
            return 200, _ok(service.scan_project(source))
        if action == "import-plan":
            source = str(payload.get("path") or "").strip()
            if not source:
                raise S03Error("需要 path", "E_BAD_REQUEST")
            return 200, _ok(service.import_preview(
                source, name=str(payload.get("name") or "").strip(),
                goal=str(payload.get("goal") or "").strip(),
                import_mode=str(payload.get("import_mode") or "copy").strip()))
        if action == "import-apply":
            token = str(payload.get("token") or "").strip()
            return 200, _ok(service.import_apply(token))
        if action == "grant-preview":
            project_id = str(payload.get("project_id") or "").strip()
            mode = str(payload.get("mode") or "").strip()
            raw = payload.get("write_allow") or []
            if isinstance(raw, str):
                raw = [line.strip() for line in raw.replace("\r", "\n").split("\n")
                       if line.strip()]
            if not isinstance(raw, list):
                raise S03Error("write_allow 必须是数组或换行文本", "E_BAD_REQUEST")
            expires = payload.get("expires_hours")
            if expires in ("", None):
                expires = None
            else:
                try:
                    expires = float(expires)
                except (TypeError, ValueError) as exc:
                    raise S03Error("expires_hours 必须是数字", "E_BAD_REQUEST") from exc
            return 200, _ok(service.grant_preview(
                project_id, mode=mode, write_allow=raw, expires_hours=expires,
                task_id=str(payload.get("task_id") or "").strip(),
                read_source=payload.get("read_source", True) is not False))
        if action == "grant-revoke":
            import getpass
            grant_id = str(payload.get("grant_id") or "").strip()
            if not grant_id:
                raise S03Error("需要 grant_id", "E_BAD_REQUEST")
            trusted_actor = "os:%s@local-ui" % getpass.getuser()
            return 200, _ok(service.grant_revoke(
                grant_id, approver=trusted_actor,
                reason=str(payload.get("reason") or "ui revoke")))
        if action == "refresh":
            return 200, _ok(service.refresh())
        if action == "exit":
            project_id = str(payload.get("project_id") or "").strip()
            if not project_id:
                raise S03Error("需要 project_id", "E_BAD_REQUEST")
            return 200, _ok(service.exit_project(project_id))
    except S03Error as exc:
        return _raise_doc(exc)
    except Exception as exc:  # noqa: BLE001
        return 500, _err("INTERNAL", "%s: %s" % (type(exc).__name__, exc))
    return None
