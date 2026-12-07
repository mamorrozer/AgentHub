# -*- coding: utf-8 -*-
"""HTTP surface: ``/api/collab/*``, mounted by the unified panel registry.

Read routes never write.  The only write route is ``POST /api/collab/action``
and every one of its actions demands an explicit ``confirmed: true`` from the
operator.  Approval / execution / merge / publish names are refused with
``MANUAL_CLI_REQUIRED`` before anything else happens, exactly like the task
centre does.
"""
from __future__ import annotations

from . import (SCHEMA, SCHEMA_BOARD, SCHEMA_CHECK, SCHEMA_EVIDENCE, SCHEMA_NEXT,
               __version__, actions, board, evidence, gates, paths as paths_mod,
               source)

GET_ROUTES = ("/api/collab/state", "/api/collab/overview", "/api/collab/task",
              "/api/collab/evidence", "/api/collab/check", "/api/collab/next",
              "/api/collab/prompt")

ALLOWED_ACTIONS = ("task-create", "prompt", "import", "review-attach",
                   "task-close", "task-reopen")
FORBIDDEN = ("approve", "approval", "run", "execute", "merge", "publish",
             "release", "reject", "grant", "authorize", "budget", "delete")


def _payload(status: int, code: str, message: str, detail=None) -> dict:
    return {"schema": SCHEMA, "ok": False, "code": code, "error": message,
            "detail": detail or {},
            "rule": "审批/执行/合并/发布只能在本地控制台完成；这里只做手工协作的登记与查看"}


def _forbidden(name: str) -> bool:
    text = str(name or "").lower()
    return any(token in text for token in FORBIDDEN)


def state() -> dict:
    info = paths_mod.describe()
    doc = {"schema": SCHEMA, "ok": True, "workspace": info,
           "tool": source.provenance(), "version": __version__,
           "routes": list(GET_ROUTES), "actions": list(ALLOWED_ACTIONS),
           "authority": "read-only projection + 人工确认的三类写入",
           "token_rule": "Token 一律 UNKNOWN；只有字符数，不估算计费。"}
    return doc


def overview(params: dict) -> dict:
    doc = board.board(params)
    doc["schema"] = SCHEMA_BOARD
    if doc.get("ok"):
        doc["check"] = {"blocking": None}
        doc["state_labels"] = board.STATE_LABEL
    return doc


def task(params: dict) -> tuple[int, dict]:
    task_id = str(params.get("task_id") or "").strip()
    if not task_id:
        return 400, _payload(400, "BAD_REQUEST", "缺少 task_id")
    loaded = source.load_all()
    if not loaded.get("configured"):
        return 409, _payload(409, "COLLAB_ROOT_NOT_CONFIGURED",
                             "协作工作区未配置。%s" % loaded.get("hint"))
    project_id = str(params.get("project_id") or "").strip()
    projects = loaded["projects"]
    if project_id:
        projects = [p for p in projects if p["project_id"] == project_id]
    row = board.find_row(projects, task_id, project_id)
    if row is None:
        return 404, _payload(404, "TASK_NOT_FOUND", "没有任务 %s" % task_id)
    project = next(p for p in loaded["projects"] if p["project_id"] == row["project_id"])
    ev = evidence.for_task(project, task_id)
    check_items = [i for i in gates.check()["items"] if task_id in (i.get("tasks") or [])]
    mod = source.modules()
    index = mod["checks"].latest_receipts(source.receipts_of(project))
    receipt = index.get(task_id) or {}
    doc = {"schema": "agenthub.collab_ui.task/1", "ok": True, "task": row,
           "evidence": ev, "risks": check_items,
           "annotations": row["annotations"],
           "receipt_checks": receipt.get("checks") or [],
           "open_items": receipt.get("open_items") or [],
           "authority": "wire display only; 不在此处批准或合并"}
    return 200, doc


def check_doc() -> dict:
    return gates.check()


def next_doc() -> dict:
    return gates.next_batch()


def prompt_doc(params: dict) -> tuple[int, dict]:
    project_id = str(params.get("project_id") or "").strip()
    task_id = str(params.get("task_id") or "").strip()
    if not task_id:
        return 400, _payload(400, "BAD_REQUEST", "缺少 task_id")
    try:
        doc = actions.prompt(project_id, task_id, save=False)
    except actions.Refused as exc:
        return exc.status, _payload(exc.status, exc.code, exc.message, exc.detail)
    doc["saved"] = ""
    doc["note"] = "只读预览：没有保存文件，也没有发送到任何地方。"
    return 200, doc


def handle_get(path: str, params: dict | None = None):
    params = params or {}
    if path == "/api/collab/state":
        return 200, state()
    if path == "/api/collab/overview":
        return 200, overview(params)
    if path == "/api/collab/task":
        return task(params)
    if path == "/api/collab/evidence":
        task_id = str(params.get("task_id") or "")
        if not task_id:
            return 400, _payload(400, "BAD_REQUEST", "缺少 task_id")
        loaded = source.load_all()
        if not loaded.get("configured"):
            return 409, _payload(409, "COLLAB_ROOT_NOT_CONFIGURED",
                                 "协作工作区未配置。%s" % loaded.get("hint"))
        project_id = str(params.get("project_id") or "")
        projects = [p for p in loaded["projects"]
                    if not project_id or p["project_id"] == project_id]
        found = None
        for project in projects:
            if any(t["task_id"] == task_id for t in project["batch"]["tasks"]):
                found = project
                break
        if found is None:
            return 404, _payload(404, "TASK_NOT_FOUND", "没有任务 %s" % task_id)
        return 200, evidence.for_task(found, task_id)
    if path == "/api/collab/check":
        return 200, check_doc()
    if path == "/api/collab/next":
        return 200, next_doc()
    if path == "/api/collab/prompt":
        return prompt_doc(params)
    return None


def dispatch(payload: dict):
    if not isinstance(payload, dict):
        return 400, _payload(400, "BAD_REQUEST", "请求体必须是 JSON 对象")
    name = str(payload.get("action") or "").strip().lower()
    body = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    if _forbidden(name):
        return 410, _payload(410, "MANUAL_CLI_REQUIRED",
                             "动作 %r 被拒绝：批准、执行、合并、发布都不在面板里。" % name)
    if name not in ALLOWED_ACTIONS:
        return 404, _payload(404, "UNKNOWN_ACTION",
                             "未知动作 %r；可用：%s" % (name, ", ".join(ALLOWED_ACTIONS)))
    try:
        if name == "task-create":
            return 200, actions.create_task(body)
        if name == "prompt":
            project_id = str(body.get("project_id") or "")
            task_id = str(body.get("task_id") or "")
            if not task_id:
                return 400, _payload(400, "BAD_REQUEST", "缺少 task_id")
            return 200, actions.prompt(project_id, task_id,
                                       save=bool(body.get("save", True)),
                                       confirmed=bool(body.get("confirmed")))
        if name == "import":
            return 200, actions.import_result(body)
        if name in ("review-attach", "task-close", "task-reopen"):
            body = dict(body)
            body["kind"] = {"review-attach": "review", "task-close": "close",
                            "task-reopen": "reopen"}[name]
            return 200, actions.annotate(body)
    except actions.Refused as exc:
        return exc.status, _payload(exc.status, exc.code, exc.message, exc.detail)
    except ValueError as exc:
        return 400, _payload(400, "INVALID", str(exc))
    except FileNotFoundError as exc:
        return 404, _payload(404, "NOT_FOUND", str(exc))
    return 500, _payload(500, "ACTION_FAILED", "动作没有返回结果：%s" % name)


def handle_post(path: str, payload: dict):
    if path != "/api/collab/action":
        return None
    try:
        return dispatch(payload)
    except Exception as exc:  # noqa: BLE001 - the page shows the error instead of dying
        return 500, _payload(500, "ACTION_FAILED", "%s: %s" % (type(exc).__name__, exc))


def ping() -> dict:
    return {"schema": SCHEMA, "ok": True, "routes": len(GET_ROUTES),
            "actions": list(ALLOWED_ACTIONS)}
