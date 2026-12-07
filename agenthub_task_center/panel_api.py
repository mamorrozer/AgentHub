# -*- coding: utf-8 -*-
"""HTTP surface for the task centre.

Mounted by the L05 gateway as ``/api/taskcenter/*``.  The server imports this
module lazily and tolerates its absence, exactly like the P03 usability layer.

    GET  /api/taskcenter/overview?state=&project=&client=&template=&q=&source=
    GET  /api/taskcenter/task?source=&task_id=
    GET  /api/taskcenter/result?source=&task_id=&offset=&max_bytes=
    GET  /api/taskcenter/report?scope=concise|full|index&save=
    GET  /api/taskcenter/handoff?task_id=&source=&save=
    GET  /api/taskcenter/form
    GET  /api/taskcenter/plans
    POST /api/taskcenter/action   {"action": ..., "payload": {...}}

There is deliberately **no** route that approves, runs, rejects, reconciles,
repairs or grants: those names are refused with ``MANUAL_CLI_REQUIRED`` so a UI
bug cannot become an authorisation bypass.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import (VERSION, actions, config as cfg, drafts, handoff, identity,
               model, n02_ledger, paths, reports, templates)

SCHEMA = "agenthub.taskcenter.api/1"

GET_ROUTES = (
    ("/api/taskcenter/overview", "overview"),
    ("/api/taskcenter/task", "task"),
    ("/api/taskcenter/result", "result"),
    ("/api/taskcenter/report", "report"),
    ("/api/taskcenter/handoff", "handoff"),
    ("/api/taskcenter/form", "form"),
    ("/api/taskcenter/plans", "plans"),
    ("/api/taskcenter/identity", "identity"),
)

ALLOWED_ACTIONS = {"draft-compose", "draft-validate", "draft-write", "batch-create",
                   "copy-requirement", "cancel-request", "report-write",
                   "handoff-write"}
FORBIDDEN = ("approve", "approval", "run", "execute", "reject", "reconcile",
             "repair", "grant", "budget", "authorize", "permission", "reserve")


class Refused(Exception):
    def __init__(self, message: str, code: str = "TASKCENTER_FORBIDDEN",
                 status: int = 403, detail: dict | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.detail = detail or {}
        self.payload = {"schema": SCHEMA, "ok": False, "code": code, "error": message,
                        "detail": self.detail,
                        "rule": "审批/执行/修复/取消状态变更只能在本地 agenthub-admin.cmd 完成"}


def _config() -> cfg.TaskCentreConfig:
    return cfg.load()


def _collection(params: dict, config, *, verify_artifacts: bool = False) -> dict:
    return model.collect(
        config,
        state=params.get("state") or None,
        project=params.get("project") or None,
        client=params.get("client") or None,
        template=params.get("template") or None,
        q=params.get("q") or None,
        source=params.get("source") or None,
        priority=params.get("priority") or None,
        batch=params.get("batch") or None,
        stale=str(params.get("stale") or "hide"),
        verify_artifacts=verify_artifacts)


def overview(params: dict) -> dict:
    config = _config()
    collection = _collection(params, config)
    collection["identity"] = identity()
    collection["config"] = config.to_dict()
    return collection


def task(params: dict) -> dict:
    config = _config()
    source_id = params.get("source") or ""
    task_id = params.get("task_id") or ""
    if not task_id:
        raise Refused("缺少 task_id", "BAD_REQUEST", 400)
    if not source_id and len(config.sources) == 1:
        source_id = config.sources[0].id
    source = config.source(source_id)
    if source is None:
        raise Refused("未知来源：%s" % source_id, "SOURCE_UNKNOWN", 404)
    collection = model.collect(config, source=source_id, verify_artifacts=True)
    found = model.find(collection, source_id, task_id)
    if not found:
        raise Refused("该来源下没有此任务：%s" % task_id, "TASK_NOT_FOUND", 404)
    detail = {"schema": "agenthub.taskcenter.task-detail/1", "task": found,
              "source": source.to_dict()}
    if found["origin"] == "ledger":
        ledger = n02_ledger.task_detail(source, task_id)
        detail["ledger"] = {
            "state": ledger.get("state"), "controller_status": ledger.get("controller_status"),
            "result_status": ledger.get("result_status"),
            "plan_id": ledger.get("plan_id"), "plan_sha256": ledger.get("plan_sha256"),
            "authorization": ledger.get("authorization"),
            "reservation_id": ledger.get("reservation_id"),
            "export_rel_path": ledger.get("export_rel_path"),
            "export_sha256": ledger.get("export_sha256"),
            "updated_at": ledger.get("updated_at"),
            "events": ledger.get("events") or [],
            "reject": ledger.get("reject"),
            "open_mode": ledger.get("open_mode"),
        }
        detail["approval_card"] = actions.approval_card(config, source, task_id)
    return detail


def result(params: dict) -> dict:
    config = _config()
    source_id = params.get("source") or ""
    task_id = params.get("task_id") or ""
    if not task_id:
        raise Refused("缺少 task_id", "BAD_REQUEST", 400)
    if not source_id and len(config.sources) == 1:
        source_id = config.sources[0].id
    source = config.source(source_id)
    if source is None:
        raise Refused("未知来源：%s" % source_id, "SOURCE_UNKNOWN", 404)
    try:
        offset = int(params.get("offset") or 0)
        max_bytes = int(params.get("max_bytes") or actions.DEFAULT_SLICE)
    except (TypeError, ValueError):
        raise Refused("offset/max_bytes 必须是整数", "BAD_REQUEST", 400)
    return actions.result_slice(config, source, task_id, offset=offset,
                                max_bytes=max_bytes)


def report(params: dict) -> dict:
    config = _config()
    scope = params.get("scope") or "concise"
    collection = _collection(params, config, verify_artifacts=True)
    rendered = reports.render(config, collection, scope)
    # v0.4.0: a GET never writes.  ``save`` is accepted for compatibility but
    # ignored; persistence is only reachable through POST action report-write.
    rendered["save_ignored"] = True
    rendered["write_route"] = "POST /api/taskcenter/action {action: report-write}"
    return rendered


def handoff_view(params: dict) -> dict:
    config = _config()
    collection = _collection(params, config)
    doc = handoff.build(config, collection, task_id=params.get("task_id") or "",
                        source=params.get("source") or "")
    doc["save_ignored"] = True
    doc["write_route"] = "POST /api/taskcenter/action {action: handoff-write}"
    return doc


def form() -> dict:
    config = _config()
    doc = drafts.options(config)
    doc["identity"] = identity()
    doc["config"] = config.to_dict()
    return doc


def plans() -> dict:
    config = _config()
    index = model.load_plans(config.plans_dir)
    items = []
    seen = {}
    for task_id, plan in index.items():
        key = plan["plan_id"]
        if key not in seen:
            seen[key] = {"plan_id": key, "name": plan.get("plan_name"),
                         "file": plan.get("plan_file"), "created_at": plan.get("created_at"),
                         "tasks": []}
        seen[key]["tasks"].append({"task_id": task_id, "priority": plan.get("priority"),
                                   "depends_on": plan.get("depends_on"),
                                   "worker_pref": plan.get("worker_pref")})
    items = list(seen.values())
    staged = []
    if Path(config.staged_dir).is_dir():
        for path in sorted(Path(config.staged_dir).glob("*.json"))[:80]:
            staged.append({"file": path.name, "bytes": path.stat().st_size})
    return {"schema": "agenthub.taskcenter.plans/1", "plans": items, "staged": staged,
            "plans_dir": paths.as_posix(config.plans_dir)}


def _identity_view() -> dict:
    config = _config()
    return {"schema": SCHEMA, "identity": identity(), "config": config.to_dict(),
            "templates": templates.load(config.templates_dir)["templates"],
            "routes": [route for route, _ in GET_ROUTES],
            "actions": sorted(ALLOWED_ACTIONS)}


# ------------------------------------------------------------------ dispatch
def handle_get(path: str, params: dict | None = None):
    route = dict(GET_ROUTES).get(path)
    if not route:
        return None
    params = params or {}
    try:
        if route == "overview":
            return 200, overview(params)
        if route == "task":
            return 200, task(params)
        if route == "result":
            return 200, result(params)
        if route == "report":
            return 200, report(params)
        if route == "handoff":
            return 200, handoff_view(params)
        if route == "form":
            return 200, form()
        if route == "plans":
            return 200, plans()
        if route == "identity":
            return 200, _identity_view()
    except Refused as exc:
        return exc.status, exc.payload
    except actions.ActionRefused as exc:
        return 409, {"schema": SCHEMA, "ok": False, "code": exc.code, "error": exc.message}
    except drafts.DraftRefused as exc:
        return 400, {"schema": SCHEMA, "ok": False, "code": exc.code,
                     "error": exc.message, "detail": exc.detail}
    except n02_ledger.LedgerError as exc:
        return 503, {"schema": SCHEMA, "ok": False, "code": exc.code, "error": exc.message}
    except Exception as exc:  # noqa: BLE001 - the page shows the error instead of dying
        return 500, {"schema": SCHEMA, "ok": False, "code": "VIEW_FAILED",
                     "error": "%s: %s" % (type(exc).__name__, exc)}
    return None


def _is_forbidden(name: str) -> bool:
    text = str(name or "").lower()
    return any(token in text for token in FORBIDDEN)


def dispatch(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise Refused("请求体必须是 JSON 对象", "BAD_REQUEST", 400)
    name = str(payload.get("action") or "").strip()
    body = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    if _is_forbidden(name):
        raise Refused("动作 %r 被拒绝：审批/执行/修复/取消状态变更只能在本地 CLI 完成"
                      % name, "MANUAL_CLI_REQUIRED", 410)
    if name not in ALLOWED_ACTIONS:
        raise Refused("未知动作 %r；可用：%s" % (name, ", ".join(sorted(ALLOWED_ACTIONS))),
                      "TASKCENTER_UNKNOWN_ACTION", 404)
    config = _config()

    if name == "draft-compose":
        # Compose + validate without writing anything: this is what the form's
        # "校验" button calls, so a bad draft never touches the inbox.
        draft = drafts.compose(
            config,
            source_id=str(body.get("source") or ""),
            template=str(body.get("template") or ""),
            project_id=str(body.get("project_id") or ""),
            goal=str(body.get("goal") or ""),
            priority=str(body.get("priority") or "P2"),
            depends_on=[str(x) for x in (body.get("depends_on") or [])],
            hours=int(body.get("hours") or drafts.DEFAULT_HOURS),
            requirement_id=str(body.get("requirement_id") or ""))
        check = drafts.validate(config, draft, str(body.get("source") or ""))
        return {"schema": SCHEMA, "ok": True, "action": name,
                "draft": draft, "check": check}

    if name == "draft-validate":
        draft = body.get("draft") or {}
        source_id = str(body.get("source") or "")
        return {"schema": SCHEMA, "ok": True, "action": name,
                "check": drafts.validate(config, draft, source_id)}

    if name == "draft-write":
        draft = body.get("draft") or {}
        source_id = str(body.get("source") or "")
        result = drafts.write(config, draft, source_id,
                              staged_only=bool(body.get("staged_only")))
        return {"schema": SCHEMA, "ok": True, "action": name, "result": result}

    if name == "batch-create":
        items = body.get("items") or []
        result = drafts.create_batch(config, str(body.get("source") or ""), items,
                                     name=str(body.get("name") or ""),
                                     priority=str(body.get("priority") or "P2"),
                                     staged_only=bool(body.get("staged_only")))
        return {"schema": SCHEMA, "ok": True, "action": name, "result": result}

    if name == "copy-requirement":
        result = drafts.copy_requirement(
            config, str(body.get("source") or ""), str(body.get("task_id") or ""),
            goal_suffix=str(body.get("goal_suffix") or ""),
            hours=int(body.get("hours") or drafts.DEFAULT_HOURS),
            new_task_id=str(body.get("new_task_id") or ""))
        if body.get("write") and result.get("ok"):
            written = drafts.write(config, result["draft"], str(body.get("source") or ""),
                                   staged_only=bool(body.get("staged_only")))
            result["written"] = written
        return {"schema": SCHEMA, "ok": True, "action": name, "result": result}

    if name == "cancel-request":
        source = config.source(str(body.get("source") or ""))
        if source is None:
            raise Refused("未知来源：%s" % body.get("source"), "SOURCE_UNKNOWN", 404)
        result = actions.cancel_request(config, source, str(body.get("task_id") or ""),
                                        str(body.get("reason") or ""))
        return {"schema": SCHEMA, "ok": True, "action": name, "result": result}

    if name == "report-write":
        collection = _collection({"source": body.get("source")}, config, verify_artifacts=True)
        result = reports.write(config, collection, str(body.get("scope") or "concise"))
        return {"schema": SCHEMA, "ok": True, "action": name, "result": result}

    if name == "handoff-write":
        collection = model.collect(config)
        result = handoff.write(config, collection,
                               task_id=str(body.get("task_id") or ""),
                               source=str(body.get("source") or ""))
        return {"schema": SCHEMA, "ok": True, "action": name, "result": result}

    raise Refused("未实现动作 %r" % name, "TASKCENTER_UNKNOWN_ACTION", 404)


def handle_post(path: str, payload: dict):
    if path != "/api/taskcenter/action":
        return None
    try:
        return 200, dispatch(payload)
    except Refused as exc:
        return exc.status, exc.payload
    except drafts.DraftRefused as exc:
        return 400, {"schema": SCHEMA, "ok": False, "code": exc.code,
                     "error": exc.message, "detail": exc.detail}
    except actions.ActionRefused as exc:
        return 409, {"schema": SCHEMA, "ok": False, "code": exc.code, "error": exc.message}
    except Exception as exc:  # noqa: BLE001
        return 500, {"schema": SCHEMA, "ok": False, "code": "ACTION_FAILED",
                     "error": "%s: %s" % (type(exc).__name__, exc)}


def ping() -> dict:
    return {"schema": SCHEMA, "ok": True, "version": VERSION,
            "routes": len(GET_ROUTES), "actions": sorted(ALLOWED_ACTIONS)}
