# -*- coding: utf-8 -*-
"""The real ``agenthub.v040.model/1`` builder (V02 product integration).

This is the *server* side of the unified interface the v0.4.0 UI consumes.
Every field is projected from the live authorities already running inside the
release tree:

* projects   -> S03 catalog (project authority) + U07 identity registry;
* tasks      -> N02 ledger through ``agenthub_task_center.model``;
* ai         -> L05 live capability matrix + S04 routing gate + L05 cost view;
* workspace  -> S05/S08 module APIs when they are running (loopback probe);
* testing    -> S07 testing studio read model;
* dev        -> S09 snapshot written by the S09 CLI;
* settings   -> one product identity + fail-closed data root.

Hard rules:

* GET never writes.  Probes are read-only; no module is asked to mutate state.
* Missing data is ``unknown`` / ``unavailable`` with a reason, never zero and
  never fabricated.
* Synthetic demo data is not served by this endpoint (``demo=1`` -> 404).
"""
from __future__ import annotations

import json
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
TESTING_DIR = ROOT / "testing_studio"
for _entry in (ROOT, ROOT / "src", APP_DIR, TESTING_DIR):
    if _entry.is_dir() and str(_entry) not in sys.path:
        sys.path.insert(0, str(_entry))

from . import BUILD_ID, CHANNEL, VERSION, data_root, identity  # noqa: E402

SCHEMA = "agenthub.v040.model/1"

TRUTH = ("live", "offline", "synthetic", "unconfigured", "unavailable",
         "failed", "pending", "running", "completed", "unknown", "stale")

REASONS = {
    "ARTIFACT_MISSING": "产物缺失：任务声明了产物但文件或哈希不存在",
    "UNCERTAIN": "结果不确定：账本与产物不一致，需要人工复核",
    "MODEL_ROUTER_QUOTA_UNKNOWN": "模型路由额度未知；不按 0 计",
    "LOCAL_COMMAND_FAILED": "本机命令失败：查看 RESULT 与日志",
    "BLOCKED_BY_DEP": "被前置任务阻塞",
    "ADAPTER_ERROR": "桥接层拒绝或失败",
}

ONLINE_RULE = "在线 Worker 默认关闭；安装、登录与预算授权都不等于在线可用"


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z")


def _read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def _version_doc() -> dict:
    return _read_json(ROOT / "VERSION.json", {}) or {}


def _attempt(fn, default):
    try:
        return fn(), ""
    except Exception as exc:  # noqa: BLE001 - a broken section degrades loudly
        return default, "%s: %s" % (type(exc).__name__, exc)


def _task_alias(project_id: str) -> str:
    return "s03-" + str(project_id or "").replace("_", "-").lower()


def _canonical_from_alias(alias: str) -> str:
    text = str(alias or "")
    return text[4:].replace("-", "_") if text.startswith("s03-") else text


# --------------------------------------------------------------------------
# tasks (N02 ledger via S02 read model)
# --------------------------------------------------------------------------

def _task_collection():
    from agenthub_task_center import config as tc_config
    from agenthub_task_center import model as tc_model
    config = tc_config.load()
    return tc_model.collect(config)


def _rows(tasks: list) -> list:
    rows = []
    for task in tasks:
        runtime = task.get("runtime") or {}
        clients = runtime.get("clients") or []
        failure = task.get("failure") or {}
        rows.append({
            "project": task.get("project_name") or task.get("project_id") or "（未分派）",
            "project_id": task.get("project_id") or "",
            "step_id": task.get("task_id") or "",
            "title": task.get("goal") or "(无目标)",
            "agent": (clients[0].get("client") if clients else "") or
                     ("local" if runtime.get("engine") == "n04" else "—"),
            "role": task.get("template_title") or task.get("template") or "—",
            "status": task.get("state_group") or "unknown",
            "state": task.get("state") or "",
            "reason_code": failure.get("code") or "",
            "reason": failure.get("summary") or task.get("last_error") or "",
            "started_at": task.get("received_at") or "",
            "elapsed_seconds": task.get("duration_seconds"),
            "takeover": bool(task.get("running_orphan")),
            "origin": task.get("origin") or "",
        })
    return rows


def _summary(counts: dict, tasks: list) -> dict:
    running = int(counts.get("running", 0))
    failed = int(counts.get("failed", 0)) + int(counts.get("uncertain", 0))
    queued = sum(int(counts.get(state, 0)) for state in ("approved", "pending", "remote_draft"))
    completed = int(counts.get("done", 0))
    return {
        "running": running, "failed": failed, "queued": queued,
        "completed": completed,
        "total": len(tasks),
        "parallel_limit": None,
        "process_running": running > 0,
    }


def _drafts(tasks: list) -> list:
    out = []
    for task in tasks:
        if task.get("origin") != "draft":
            continue
        out.append({
            "task_id": task.get("task_id") or "",
            "state": task.get("draft_state") or task.get("state") or "unknown",
            "scale": task.get("template_title") or task.get("template") or "—",
            "goal": task.get("goal") or "",
            "project_id": task.get("project_id") or "",
            "mode": task.get("mode") or "local",
            "priority": task.get("priority") or "",
            "updated_at": task.get("updated_at") or "",
            "content_sha256": task.get("content_sha256") or "",
            "last_error": task.get("last_error") or "",
            "truth": "live",
        })
    return out


def _batches(tasks: list) -> list:
    batches = {}
    for task in tasks:
        plan = task.get("plan") or {}
        if not plan.get("id"):
            continue
        entry = batches.setdefault(plan["id"], {
            "batch_id": plan["id"], "strategy": plan.get("name") or plan["id"],
            "created_at": "", "state": "live", "tasks": [],
        })
        entry["tasks"].append({
            "task_id": task.get("task_id") or "",
            "state": task.get("state_group") or "unknown",
            "goal": task.get("goal") or "",
        })
    return list(batches.values())


def _dag(tasks: list) -> dict:
    candidate = next((t for t in tasks if (t.get("dag") or {}).get("steps")), None)
    if not candidate:
        return {"steps": [], "edges": [], "task_id": "", "truth": "unknown"}
    dag = candidate["dag"]
    steps = []
    for step in dag.get("steps") or []:
        steps.append({
            "id": step.get("step_id") or "",
            "title": step.get("title") or "",
            "agent": step.get("agent") or "—",
            "status": step.get("status") or "PLANNED",
            "depends_on": step.get("depends_on") or [],
            "stage": "计划",
        })
    return {"steps": steps, "edges": [], "task_id": candidate.get("task_id") or "",
            "planned_count": dag.get("planned_count"), "percent": dag.get("percent"),
            "truth": "live"}


def _approvals(tasks: list) -> list:
    out = []
    for task in tasks:
        approval = task.get("approval") or {}
        state = approval.get("state")
        if state not in ("PENDING", "APPROVED") and not (
                task.get("state") == "RECEIVED"):
            continue
        pending = state not in ("PENDING", "APPROVED")
        availability = approval.get("availability")
        blocked = isinstance(availability, dict) and availability.get("ok") is not True
        out.append({
            "kind": "task",
            "id": "%s#%s" % (task.get("task_id"), state or "RECEIVED"),
            "project": task.get("project_name") or task.get("project_id") or "",
            "requested_by": task.get("requested_by") or "owner",
            "requested_at": task.get("received_at") or "",
            "expires_at": task.get("expires_at") or "",
            "approval_expires_at": approval.get("expires_at") or "",
            "confirm_phrase": "" if blocked else approval.get("phrase") or "（审批短语由本机 CLI 生成）",
            "command": "" if blocked else approval.get("command") or (
                "agenthub-admin.cmd task-run %s" % (task.get("task_id") or "")
                if state == "APPROVED" else
                "agenthub-admin.cmd task-approve %s" % (task.get("task_id") or "")),
            "task_id": task.get("task_id") or "",
            "state": "PENDING" if pending else state,
            "digest": approval.get("digest") or "",
            "approved_by": approval.get("approved_by") or "",
            "availability": availability,
            "note": approval.get("note") or approval.get("rule") or (
                "已收到草稿，等待本机终端批准" if pending else ""),
            "truth": "live",
        })
    return out


def _artifacts(tasks: list) -> list:
    out = []
    for task in tasks:
        for item in task.get("artifacts") or []:
            out.append({
                "project": task.get("project_name") or task.get("project_id") or "",
                "step_id": task.get("task_id") or "",
                "path": item.get("path") or item.get("rel_path") or "",
                "bytes": item.get("bytes") or item.get("size"),
                "sha256": item.get("sha256") or "",
                "verified": bool(item.get("verified")) and not item.get("missing"),
                "missing": bool(item.get("missing")),
            })
    return out[:400]


def _tasks_block(tasks: list, collection_error: str) -> dict:
    if collection_error:
        return {
            "summary": {"running": 0, "failed": 0, "queued": 0, "completed": 0,
                        "total": 0, "parallel_limit": None, "process_running": False},
            "process": {"running": False, "pid": None, "run_id": ""},
            "rows": [], "groups": {"running": [], "failed": [], "queued": [], "done": []},
            "drafts": [], "batches": [], "dag": {"steps": [], "edges": []},
            "approvals": [], "artifacts": [], "reasons": dict(REASONS),
            "available": False, "reason": collection_error,
        }
    counts = {}
    for task in tasks:
        group = task.get("state_group") or "unknown"
        counts[group] = counts.get(group, 0) + 1
    summary = _summary(counts, tasks)
    rows = _rows(tasks)
    groups = {"running": [], "failed": [], "queued": [], "done": []}
    for row in rows:
        group = row["status"]
        if group == "running":
            groups["running"].append(row)
        elif group in ("failed", "uncertain"):
            groups["failed"].append(row)
        elif group in ("approved", "pending", "remote_draft"):
            groups["queued"].append(row)
        elif group == "done":
            groups["done"].append(row)
    return {
        "summary": summary,
        "process": {"running": summary["running"] > 0, "pid": None, "run_id": ""},
        "rows": rows[:300],
        "groups": groups,
        "drafts": _drafts(tasks),
        "batches": _batches(tasks),
        "dag": _dag(tasks),
        "approvals": _approvals(tasks),
        "artifacts": _artifacts(tasks),
        "reasons": dict(REASONS),
        "available": True,
        "reason": "",
        "counts": counts,
        "scheduling": {"basis": "plan_metadata", "n04_verified": False},
    }


# --------------------------------------------------------------------------
# projects (S03 + U07 identity)
# --------------------------------------------------------------------------

def _s03_rows() -> tuple[list, str]:
    def run():
        from agenthub_projects import service
        return (service.list_projects() or {}).get("projects") or []
    return _attempt(run, [])


def _identity_rows() -> tuple[list, str]:
    def run():
        from agenthub_project_identity import Resolver
        return Resolver().list_projects(include_unregistered=True)
    return _attempt(run, [])


def _grant_block(row: dict) -> dict:
    grant = row.get("grant") or {}
    mode = grant.get("mode")
    status = grant.get("status")
    if status == "active":
        state, reason = "live", "授权有效（%s）" % (mode or "read_only")
    elif status == "pending":
        state, reason = "pending", "授权待本机批准"
    elif status == "expired":
        state, reason = "stale", "授权已过期"
    elif status == "revoked":
        state, reason = "unavailable", "授权已撤销"
    else:
        state, reason = "unconfigured", "没有授权记录（registry 路径校验不是 OS 沙箱）"
    return {"mode": mode or "none", "state": state, "reason": reason,
            "scope": ["exclusive_workspace_only"], "expires_at": grant.get("expires_at")}


def _projects_block(tasks: list) -> tuple[list, str, str]:
    s03, s03_err = _s03_rows()
    ident, ident_err = _identity_rows()
    by_id = {}
    for row in s03:
        by_id[str(row.get("project_id"))] = row
    by_path = {}
    for row in s03:
        target = (row.get("target") or "").strip()
        if target:
            by_path[os.path.normcase(os.path.normpath(target))] = row
    ident_by_path = {}
    for row in ident:
        root = row.get("state_root")
        if root:
            ident_by_path[os.path.normcase(os.path.normpath(str(root)))] = row

    alias_counts = {}
    for task in tasks:
        key = _canonical_from_alias(task.get("project_id") or "")
        alias_counts.setdefault(key, {"total": 0, "completed": 0, "running": 0,
                                      "failed": 0})
        bucket = alias_counts[key]
        bucket["total"] += 1
        group = task.get("state_group")
        if group == "done":
            bucket["completed"] += 1
        elif group in ("approved", "running"):
            bucket["running"] += 1
        elif group in ("failed", "uncertain"):
            bucket["failed"] += 1

    # S03 is the project authority: its project_id is the one id every surface
    # (N02 alias, grants, CLI, MCP config) already uses.  U07's registry is
    # joined by state_root, never allowed to publish a second visible id.
    out = []
    seen = set()
    for row in s03:
        pid = str(row.get("project_id") or "")
        if not pid or pid in seen:
            continue
        seen.add(pid)
        target = (row.get("target") or "").strip()
        match = ident_by_path.get(os.path.normcase(os.path.normpath(target))) if target else None
        counts = alias_counts.get(pid) or {"total": 0, "completed": 0, "running": 0,
                                          "failed": 0}
        out.append({
            "id": pid,
            "name": row.get("display_name") or Path(target or pid).name,
            "path": target,
            "workspace_root": str((match or {}).get("workspace_root")
                                  or row.get("workspace_root") or target),
            "type": row.get("stack_id") or "local",
            "stack": row.get("stack") or "—",
            "goal": row.get("goal") or "",
            "counts": counts,
            "grant": _grant_block(row),
            "registered": True,
            "updated_at": row.get("updated_at") or (match or {}).get("updated_at") or "",
            "truth": "live",
            "identity": {
                "project_id": pid,
                "identity_id": (match or {}).get("project_id") or "",
                "state_root": target,
                "workspace_root": str((match or {}).get("workspace_root") or target),
                "registered": True,
                "n02_alias": _task_alias(pid),
            },
        })

    # U07 projects that S03 has never imported are still visible, but read-only
    # and explicitly marked as not part of the S03 grant/import authority.
    for row in ident:
        pid = str(row.get("project_id") or "")
        root = str(row.get("state_root") or "")
        if not pid or pid in seen:
            continue
        if root and os.path.normcase(os.path.normpath(root)) in by_path:
            continue
        seen.add(pid)
        counts = alias_counts.get(pid) or {"total": 0, "completed": 0, "running": 0,
                                          "failed": 0}
        out.append({
            "id": pid,
            "name": row.get("display_name") or Path(root or pid).name,
            "path": root,
            "workspace_root": str(row.get("workspace_root") or root),
            "type": row.get("kind") or "local",
            "stack": row.get("kind") or "—",
            "goal": "",
            "counts": counts,
            "grant": _grant_block({}),
            "registered": bool(row.get("registered")),
            "updated_at": row.get("updated_at") or "",
            "truth": "offline" if not row.get("registered") else "live",
            "identity": {
                "project_id": pid, "identity_id": pid, "state_root": root,
                "workspace_root": str(row.get("workspace_root") or root),
                "registered": bool(row.get("registered")),
                "n02_alias": _task_alias(pid),
            },
        })
    out.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    error = "; ".join(x for x in (s03_err, ident_err) if x)
    return out, error, ""


def _pick_project(projects: list, wanted: str) -> str:
    text = str(wanted or "").strip()
    if not text:
        return projects[0]["id"] if projects else ""
    low = text.lower()
    for row in projects:
        values = [row["id"], row["name"], row["path"], row.get("workspace_root") or ""]
        if any(str(v).lower() == low for v in values):
            return row["id"]
    for row in projects:
        if low in str(row["id"]).lower() or low in str(row["name"]).lower():
            return row["id"]
    return text


# --------------------------------------------------------------------------
# ai (L05 live matrix + S04 + cost)
# --------------------------------------------------------------------------

def _l05_view(name: str) -> tuple[dict, str]:
    cached = _L05_CACHE.get(name)
    if cached and (time.monotonic() - cached[0]) < 15.0:
        return cached[1], cached[2]

    def run():
        from l05 import l05_views
        doc = l05_views.view(name)
        if isinstance(doc, dict) and "data" in doc and "ok" in doc:
            return doc.get("data") or {}
        return doc or {}
    result = _attempt(run, {})
    _L05_CACHE[name] = (time.monotonic(), result[0], result[1])
    return result


_L05_CACHE: dict = {}


def _ai_block(project_row: dict | None) -> tuple[dict, str]:
    ai_doc, ai_err = _l05_view("ai")
    cost_doc, cost_err = _l05_view("cost")
    summary = ai_doc.get("summary") or {}
    clients = []
    for item in (ai_doc.get("blocks") or {}).get("clients") or []:
        clients.append({
            "id": item.get("agent") or "",
            "name": item.get("label") or item.get("agent") or "",
            "version": item.get("version") or "UNKNOWN",
            "installed": item.get("installed"),
            "connection": item.get("connection") or "unknown",
            "state_reason": item.get("state_reason") or "",
            "roles": item.get("roles") or [],
            "models": item.get("models") or [],
            "auth": item.get("auth") or {},
            "billing": item.get("billing") or {},
            "quota": item.get("quota") or {},
            "online_verified": bool(item.get("online_verified")),
            "verification": item.get("verification") or {},
            "selectable": bool(item.get("selectable")),
            "block_reason": item.get("block_reason") or "",
            "truth": "live" if item.get("online_verified") else (
                "offline" if item.get("connection") == "connected" else "unavailable"),
        })

    routing = {"policy": {"mode": "balanced", "auto_switch": False,
                          "no_auto_retry": True},
               "previews": [], "truth": "unknown", "reason": ""}
    try:
        from agenthub_model_router import integration as router_integration
        target = (project_row or {}).get("path") or ""
        if target and Path(target).is_dir():
            step = {"step_id": "ROUTER-PREVIEW", "role": "implement",
                    "task_type": "implement", "agent": "auto", "risk": "low"}
            decision = router_integration.apply_routing_decision(
                {}, step, "统一界面路由预览", project=target)
            block = decision.get("model_router") or {}
            compact = block
            routing = {
                "policy": {"mode": "balanced", "auto_switch": False,
                           "no_auto_retry": True},
                "previews": [{
                    "task": "统一界面路由预览",
                    "decision": compact.get("decision") or "BYPASS",
                    "selected": (compact.get("selected") or {}).get("service_id") or "—",
                    "class": (compact.get("selected") or {}).get("resource_class") or "UNKNOWN",
                    "reasons": compact.get("reasons") or ([compact.get("detail")]
                                                          if compact.get("detail") else []),
                    "blocked": [item.get("service_id") for item in
                                compact.get("rejected") or []][:8],
                    "truth": "live",
                    "code": compact.get("code") or "",
                    "active": bool(compact.get("active")),
                }],
                "truth": "live",
                "reason": "",
            }
        else:
            routing["reason"] = "未选择工程；S04 不咨询路由"
    except Exception as exc:  # noqa: BLE001 - routing preview is optional
        routing["reason"] = "%s: %s" % (type(exc).__name__, exc)

    cost_blocks = cost_doc.get("blocks") or {}
    cost_summary = cost_doc.get("summary") or {}
    return {
        "summary": {
            "total": summary.get("total"), "connected": summary.get("connected"),
            "verified_online": summary.get("verified_online"),
            "blocked": summary.get("blocked"),
            "selectable": summary.get("selectable") if summary.get("selectable") is not None
            else sum(1 for c in clients if c["selectable"]),
            "mode": summary.get("mode") or "balanced",
            "online_worker": "disabled",
        },
        "clients": clients,
        "modes": (ai_doc.get("blocks") or {}).get("modes") or {},
        "catalog": {"families": [], "truth": "unavailable",
                    "reason": "S04 catalog 只在本机 CLI 输出；页面不伪造模型目录"},
        "quota": {"pools": [], "truth": "unknown",
                  "reason": "额度池共享关系未知时不支持相加；以 personal.quota 为准"},
        "routing": routing,
        "cost": {
            "kpis": cost_blocks.get("kpis") or [],
            "by_client": cost_blocks.get("by_client") or [],
            "usage": cost_blocks.get("usage_by_client") or [],
            "unknown": cost_blocks.get("unknown") or {},
            "pricing": cost_blocks.get("pricing") or {},
            "split": cost_blocks.get("split") or {},
            "summary": cost_summary,
        },
        "truth": "live" if not ai_err else "unknown",
        "reason": ai_err or cost_err,
    }


# --------------------------------------------------------------------------
# workspace (S05 / S08 loopback modules)
# --------------------------------------------------------------------------

def _http_json(url: str, opener=None, timeout: float = 2.0):
    import http.cookiejar
    if opener is None:
        opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    with opener.open(url, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


_PROBE_CACHE: dict = {}


def _probe_service(base: str):
    cached = _PROBE_CACHE.get(base)
    if cached and (time.monotonic() - cached[0]) < 10.0:
        if cached[1] is not None:
            raise cached[1]
        return cached[2]
    import http.cookiejar
    parsed = urllib.parse.urlsplit(base)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    # A closed localhost port must fail in milliseconds, not wait out two HTTP
    # timeouts on every page load.
    try:
        with socket.create_connection((host, port), timeout=0.25):
            pass
    except OSError as exc:
        err = ConnectionError("service down: %s:%s (%s)" % (host, port, exc))
        _PROBE_CACHE[base] = (time.monotonic(), err, None)
        raise err
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    try:
        opener.open(base + "/", timeout=1.0).read()
    except Exception:  # noqa: BLE001 - a 303 redirect may still carry the cookie
        pass
    data = _http_json(base + "/api/state", opener=opener, timeout=1.5)
    _PROBE_CACHE[base] = (time.monotonic(), None, data)
    return data


def _browser_block() -> dict:
    base = os.environ.get("AGENTHUB_S05_URL") or "http://127.0.0.1:8799"
    try:
        state = _probe_service(base)
    except Exception as exc:  # noqa: BLE001
        return {
            "label": "独立浏览器", "module": "S05 browser workspace",
            "state": "unavailable", "truth": "unconfigured",
            "reason": "独立浏览器服务未启动（%s）；运行 modules/s05_browser_workspace/start.cmd 后刷新"
                      % base,
            "acceptance": None, "profiles": None, "isolation": "local_only（复用 L02）",
            "policy": {"network": "loopback-only", "allow_private_network": False,
                       "allowed_hosts": ["127.0.0.1"], "blocked_navigations": None,
                       "blocked_host": ""},
            "monitors": [], "window": {}, "pids": {}, "controls": "本机服务",
            "probe_error": "%s: %s" % (type(exc).__name__, exc),
        }
    inner = state.get("state") if isinstance(state, dict) and "state" in state else state
    inner = inner or {}
    profiles = inner.get("profiles") or []
    monitors = inner.get("monitors") or []
    policy = inner.get("policy") or {}
    return {
        "label": "独立浏览器", "module": "S05 browser workspace",
        "state": "live", "truth": "live",
        "reason": "独立浏览器服务在线（loopback），profile 隔离且只允许本机",
        "acceptance": inner.get("acceptance"),
        "profiles": len(profiles) if isinstance(profiles, list) else profiles,
        "isolation": inner.get("isolation") or "local_only",
        "policy": {"network": policy.get("network") or "loopback-only",
                   "allow_private_network": bool(policy.get("allow_private_network")),
                   "allowed_hosts": policy.get("allowed_hosts") or ["127.0.0.1"],
                   "blocked_navigations": policy.get("blocked_navigations"),
                   "blocked_host": policy.get("blocked_host") or ""},
        "monitors": monitors,
        "window": inner.get("window") or {},
        "pids": inner.get("pids") or {},
        "controls": "本机服务",
    }


def _desktop_block() -> dict:
    base = os.environ.get("AGENTHUB_S08_URL") or "http://127.0.0.1:8798"
    try:
        state = _probe_service(base)
    except Exception as exc:  # noqa: BLE001
        return {
            "label": "独立桌面 · 模拟访客", "module": "S08 desktop workspace",
            "state": "unavailable", "truth": "unconfigured",
            "mode": "SIMULATED_GUEST", "mode_label": "模拟访客",
            "reason": "桌面工作空间服务未启动（%s）；运行 modules/s08_desktop_workspace 的 serve 后刷新"
                      % base,
            "checks": None,
            "capabilities": [], "layout": {}, "input": {},
            "last_frame": {}, "controls": "本机服务",
        }
    inner = state.get("state") if isinstance(state, dict) and "state" in state else state
    inner = inner or {}
    caps = []
    for item in inner.get("capabilities") or []:
        if isinstance(item, dict):
            caps.append({"id": item.get("cap_id") or item.get("id") or "",
                         "label": item.get("label") or item.get("cap_id") or "",
                         "state": item.get("state") or "unknown",
                         "reason": item.get("reason") or item.get("detail") or ""})
    frame = inner.get("last_frame") or inner.get("frame") or {}
    return {
        "label": "独立桌面 · 模拟访客", "module": "S08 desktop workspace",
        "state": "live" if inner.get("mode") == "SIMULATED_GUEST" else "live",
        "truth": "synthetic" if inner.get("mode") == "SIMULATED_GUEST" else "live",
        "mode": inner.get("mode") or "SIMULATED_GUEST",
        "mode_label": "模拟访客（SIMULATED_GUEST）",
        "reason": "本机合成访客桌面；不是真实 VM，也不是远程机器",
        "checks": inner.get("checks") or inner.get("acceptance"),
        "capabilities": caps,
        "layout": inner.get("layout") or {},
        "input": inner.get("input") or {},
        "last_frame": frame,
        "controls": "本机服务",
    }


def _workspace_block() -> dict:
    browser = _browser_block()
    desktop = _desktop_block()
    return {
        "browser": browser,
        "desktop": desktop,
        "screenshot": {
            "url": "/assets/desktop-frame.svg",
            "captured_at": "",
            "reason": "前端合成桌面画布，不是真实 VM 截图；真实画面只在 S08 本机窗口",
            "truth": "synthetic",
        },
        "sessions": [],
    }


# --------------------------------------------------------------------------
# testing (S07) and dev (S09)
# --------------------------------------------------------------------------

def _testing_block() -> dict:
    def run():
        from agenthub_testing import ui_api
        overview_status, overview = ui_api.handle_get("/api/testing/overview", {})
        if overview_status >= 400:
            raise RuntimeError((overview or {}).get("error") or "S07 overview failed")
        latest = overview.get("latest") or {}
        rid = latest.get("run_id") or ""
        coverage, defects, evidence = {}, [], []
        if rid:
            status_c, coverage = ui_api.handle_get("/api/testing/coverage", {"run_id": rid})
            coverage = coverage if status_c < 400 else {}
            status_d, defects_doc = ui_api.handle_get("/api/testing/defects", {"run_id": rid})
            defects = (defects_doc or {}).get("defects") or [] if status_d < 400 else []
            status_e, evidence_doc = ui_api.handle_get("/api/testing/evidence", {"run_id": rid})
            evidence = (evidence_doc or {}).get("entries") or [] if status_e < 400 else []
        aggregate_path = (data_root.root() / "testing_studio" / "runs" / "aggregate.json")
        aggregate = _read_json(aggregate_path, {}) or {}
        matrix = []
        for row in aggregate.get("rows") or []:
            matrix.append({
                "target": row.get("target"),
                "label": row.get("label"),
                "task": row.get("task_status"),
                "dut": row.get("dut_status"),
                "defects": row.get("defect_discovery"),
                "counts": row.get("counts") or {},
                "run_id": row.get("run_id"),
            })
        if not matrix and latest:
            # `run-all` writes aggregate.json; a single `run` only writes
            # latest.json, so mirror that one row instead of an empty matrix.
            matrix = [{
                "target": latest.get("target"), "label": latest.get("label"),
                "task": (latest.get("tri_state") or {}).get("task_status"),
                "dut": (latest.get("tri_state") or {}).get("dut_status"),
                "defects": (latest.get("tri_state") or {}).get("defect_discovery"),
                "counts": latest.get("counts") or {},
                "run_id": rid,
            }]
        from agenthub_testing import util as testing_util
        cases_doc = testing_util.read_cases(TESTING_DIR) or {}
        cases = []
        for item in (cases_doc.get("cases") or []):
            cases.append({
                "id": item.get("case_id"),
                "requirement": ",".join(item.get("requirement_ids") or []),
                "title": item.get("title"),
                "kind": item.get("category"),
                "priority": item.get("severity_if_fail"),
                "result": None,
            })
        requirements = []
        for row in coverage.get("rows") or []:
            requirements.append({
                "id": row.get("requirement_id"),
                "title": row.get("title"),
                "priority": "P1",
                "cases": row.get("designed"),
                "covered": row.get("passed"),
                "state": "covered" if row.get("status") == "PASS" else "partial",
            })
        if not requirements:
            # No run yet: still expose the designed requirement map from the
            # public protocol instead of an empty table.
            protocol_doc = _read_json(TESTING_DIR / "specs" / "snap1_protocol.json", {}) or {}
            designed: dict = {}
            for item in cases_doc.get("cases") or []:
                for req_id in item.get("requirement_ids") or []:
                    designed[req_id] = designed.get(req_id, 0) + 1
            for row in protocol_doc.get("requirements") or []:
                requirements.append({
                    "id": row.get("id"), "title": row.get("title"),
                    "priority": "P1", "cases": designed.get(row.get("id"), 0),
                    "covered": 0, "state": "pending",
                })
        tri = latest.get("tri_state") or {}
        counts = overview.get("counts") or {}
        task_detail = tri.get("task_detail") or {}
        dut_detail = tri.get("dut_detail") or {}
        defect_detail = tri.get("defect_detail") or {}
        latest_counts = latest.get("counts") or {}
        duration_ms = None
        try:
            from datetime import datetime
            start = datetime.fromisoformat(str(latest.get("started_at")).replace("Z", "+00:00"))
            end = datetime.fromisoformat(str(latest.get("finished_at")).replace("Z", "+00:00"))
            duration_ms = int((end - start).total_seconds() * 1000)
        except (TypeError, ValueError):
            duration_ms = None
        return {
            "available": True,
            "truth": "live" if latest else "offline",
            "version": overview.get("version"),
            "protocol": overview.get("protocol") or {},
            "committee": None,
            "counts": {
                "targets": counts.get("targets"),
                "runs": counts.get("runs"),
                "cases": counts.get("cases") or cases_doc.get("case_count"),
                "confirmed_defects": counts.get("confirmed_defects"),
                "requirements": coverage.get("requirement_count") or len(requirements),
            },
            "latest_run": {
                "run_id": rid, "target": latest.get("target"),
                "label": latest.get("label") or "",
                "counts": latest_counts,
                "started_at": latest.get("started_at"),
                "finished_at": latest.get("finished_at"),
                "duration_ms": duration_ms,
                "tri_state": tri,
            } if rid else None,
            "tri_state": {
                "task": {"value": tri.get("task_status") or "UNKNOWN", "label": "任务执行",
                         "detail": "计划 %s · 已归账 %s · 执行器错误 %s · 工具检查问题 %s" % (
                             task_detail.get("planned_cases"), task_detail.get("accounted_cases"),
                             task_detail.get("executor_errors"), task_detail.get("tool_check_problems"))},
                "dut": {"value": tri.get("dut_status") or "UNKNOWN", "label": "被测程序",
                        "detail": "通过 %s · 失败 %s · 阻断 %s" % (
                            dut_detail.get("pass"), dut_detail.get("fail"), dut_detail.get("blocked"))},
                "defects": {"value": tri.get("defect_discovery") or "UNKNOWN", "label": "缺陷发现",
                            "detail": "确认 %s · 待复核 %s" % (
                                defect_detail.get("confirmed"), defect_detail.get("tentative"))},
            },
            "requirements": requirements,
            "cases": cases,
            "matrix": matrix,
            "defects": [{
                "id": d.get("defect_id") or d.get("id"),
                "target": d.get("target"), "case": d.get("case_id") or d.get("case"),
                "summary": d.get("summary") or d.get("title"),
                "evidence": d.get("minimal_repro") or d.get("evidence_path") or "",
                "status": d.get("status"),
            } for d in defects],
            "evidence": [{"path": e.get("path"), "bytes": e.get("bytes"),
                          "sha256": e.get("sha256"), "kind": e.get("kind"),
                          "truth": "live"}
                         for e in evidence[:80]],
            "policy": overview.get("policy") or {},
            "reason": "",
        }

    block, err = _attempt(run, None)
    if block:
        return block
    return {
        "available": False, "truth": "unavailable",
        "reason": "S07 接口不可用：%s" % err,
        "counts": {}, "latest_run": {}, "tri_state": {}, "requirements": [],
        "cases": [], "matrix": [], "defects": [], "evidence": [], "protocol": {},
        "policy": {},
    }


def _dev_block() -> dict:
    try:
        from . import devops_bridge
        info = devops_bridge.describe()
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "truth": "unavailable",
                "reason": "%s: %s" % (type(exc).__name__, exc), "project": {},
                "tasks": [], "patches": [], "conflicts": [], "merge_plan": {},
                "release": {}, "preflight": {}, "lifecycle": {}}
    if info.get("state") != "ok":
        return {"available": False, "truth": "unavailable",
                "reason": "S09 快照不可用（%s）：%s" % (info.get("state"), info.get("path")),
                "project": {}, "tasks": [], "patches": [], "conflicts": [],
                "merge_plan": {}, "release": {}, "preflight": {}, "lifecycle": {}}
    doc = _read_json(Path(info["path"]), {}) or {}
    project = dict(doc.get("project") or {})
    assignment_counts = {}
    for item in doc.get("tasks") or []:
        key = str(item.get("assignment_status") or "UNKNOWN").upper()
        assignment_counts[key] = assignment_counts.get(key, 0) + 1
    conflict_summary = doc.get("conflict_summary") or {}
    project["counts"] = {
        "assignments": assignment_counts,
        "patches": len(doc.get("patches") or []),
        "conflicts": len(doc.get("conflicts") or []),
        "conflict_errors": int(conflict_summary.get("errors") or 0),
        "conflict_warnings": int(conflict_summary.get("warnings") or 0),
    }
    return {
        "available": True,
        "truth": "offline",
        "generated_at": doc.get("generated_at"),
        "project": project,
        "tasks": doc.get("tasks") or [],
        "patches": doc.get("patches") or [],
        "conflicts": doc.get("conflicts") or [],
        "merge_plan": doc.get("merge_plan") or {},
        "release": doc.get("release") or {},
        "preflight": doc.get("preflight") or {},
        "lifecycle": doc.get("lifecycle") or {},
        "snapshot_path": info.get("path") or "",
        "reason": "来自 S09 只读快照；不是实时调度状态",
    }


# --------------------------------------------------------------------------
# home + services + settings
# --------------------------------------------------------------------------

def _home_block(projects, tasks_block, ai_block, testing_block, dev_block,
                workspace_block, current_id) -> dict:
    current = next((p for p in projects if p["id"] == current_id), None)
    summary = tasks_block["summary"]
    total = summary["total"]
    completed = summary["completed"]
    percent = round(completed / total * 100, 1) if total else 0.0
    actions = []
    for approval in tasks_block["approvals"]:
        actions.append({
            "kind": "approval", "title": "待本机确认：%s" % approval["task_id"],
            "why": "批准只能在真实终端执行；网页只复制命令",
            "meta": [approval.get("state") or "", approval.get("expires_at") or ""],
            "project": approval.get("project") or "", "ref": approval["id"],
            "action": "复制审批命令", "tone": "warn", "truth": "live",
        })
    for row in tasks_block["groups"]["failed"][:6]:
        actions.append({
            "kind": "failure" if row["status"] == "failed" else "uncertain",
            "title": "%s 需要核对" % row["step_id"],
            "why": row.get("reason") or row.get("reason_code") or "结果不一致",
            "meta": [row.get("status") or "", row.get("role") or ""],
            "project": row.get("project") or "", "ref": row.get("step_id") or "",
            "action": "打开任务", "tone": "bad", "truth": "live",
        })
    for client in (ai_block.get("clients") or []):
        if client.get("selectable") or client.get("id") == "local":
            continue
        if client.get("connection") == "connected":
            continue
        actions.append({
            "kind": "ai", "title": "%s 不可直接选用" % (client.get("name") or client.get("id")),
            "why": client.get("block_reason") or "未认证或无可用连接",
            "meta": [client.get("connection") or "unknown", client.get("version") or ""],
            "project": "", "ref": client.get("id") or "", "action": "查看 AI 页",
            "tone": "info", "truth": "offline",
        })
    if testing_block.get("available") and testing_block.get("latest_run"):
        tri = testing_block.get("tri_state") or {}
        task_value = (tri.get("task") or {}).get("value") if isinstance(tri.get("task"), dict) else tri.get("task")
        dut_value = (tri.get("dut") or {}).get("value") if isinstance(tri.get("dut"), dict) else tri.get("dut")
        defect_value = (tri.get("defects") or {}).get("value") if isinstance(tri.get("defects"), dict) else tri.get("defects")
        if task_value != "SUCCESS" or dut_value != "PASS":
            actions.append({
                "kind": "testing", "title": "测试结果需要复核",
                "why": "任务 %s / 被测 %s / 缺陷 %s（三态不合并）"
                       % (task_value, dut_value, defect_value),
                "meta": [testing_block["latest_run"].get("target") or ""],
                "project": "", "ref": testing_block["latest_run"].get("run_id") or "",
                "action": "查看测试", "tone": "warn", "truth": testing_block.get("truth"),
            })
    if not dev_block.get("available"):
        actions.append({
            "kind": "integration", "title": "S09 开发协作快照未生成",
            "why": dev_block.get("reason") or "开发协作页缺少快照",
            "meta": ["S09"], "project": "", "ref": "devops", "action": "查看原因",
            "tone": "info", "truth": "unconfigured",
        })
    pipeline = [
        {"id": "ai", "label": "AI", "state": "running" if ai_block["summary"].get("verified_online") else "idle",
         "detail": "%s 个客户端可选 · 在线 Worker 关闭" % ai_block["summary"].get("selectable")},
        {"id": "tasks", "label": "任务", "state": "running" if summary["running"] else (
            "failed" if summary["failed"] else "idle"),
         "detail": "%s 运行 · %s 失败 · %s 排队 · %s 完成"
                   % (summary["running"], summary["failed"], summary["queued"],
                      summary["completed"])},
        {"id": "workspace", "label": "工作区", "state": "live"
         if (workspace_block["browser"]["state"] == "live"
             or workspace_block["desktop"]["state"] == "live") else "unavailable",
         "detail": "浏览器 %s · 桌面 %s" % (
             "在线" if workspace_block["browser"]["state"] == "live" else "按需启动",
             "SIMULATED_GUEST")},
        {"id": "cost", "label": "成本", "state": "offline",
         "detail": "真实模型调用 0 次；预算 0（本地执行不计模型费）"},
    ]
    activity = []
    for row in tasks_block["rows"][:8]:
        activity.append({"at": row.get("started_at") or "", "actor": row.get("agent") or "",
                         "action": row.get("status") or "", "target": row.get("step_id") or "",
                         "result": (row.get("reason") or "")[:60]})
    return {
        "summary": {
            "running": summary["running"], "failed": summary["failed"],
            "percent": percent, "goal": (current or {}).get("goal") or "",
            "display_name": (current or {}).get("name") or "（无工程）",
            "ai_selectable": ai_block["summary"].get("selectable"),
            "ai_total": ai_block["summary"].get("total"),
            "project_count": len(projects),
        },
        "current": {
            "goal": (current or {}).get("goal") or "（未选择工程）",
            "percent": percent,
            "next": {
                "step_id": (tasks_block["dag"].get("steps") or [{}])[0].get("id") or "",
                "title": (tasks_block["dag"].get("steps") or [{}])[0].get("title") or "",
                "agent": (tasks_block["dag"].get("steps") or [{}])[0].get("agent") or "",
                "project": (current or {}).get("name") or "",
            },
        },
        "actions": actions,
        "pipeline": pipeline,
        "activity": activity,
        "truth": "live",
    }


def _services_block(workspace, testing_block, dev_block) -> list:
    comps = identity.components()
    rows = [{
        "id": "ONLINE-WORKER", "label": "在线 Worker",
        "state": "unavailable", "truth": "unavailable", "online_count": 0,
        "detail": ONLINE_RULE,
    }, {
        "id": "L05", "label": "统一控制台", "state": "live", "truth": "live",
        "detail": "127.0.0.1 loopback；本页由同一进程提供",
    }]
    for comp in comps:
        rows.append({"id": comp["id"], "label": comp["label"],
                     "state": "live" if comp["installed"] else "unconfigured",
                     "truth": "live" if comp["installed"] else "unconfigured",
                     "detail": "%s · %s" % (comp["version"], comp["role"])})
    rows.append({"id": "S05", "label": "S05 浏览器工作空间",
                 "state": workspace["browser"]["state"],
                 "truth": workspace["browser"]["truth"],
                 "detail": workspace["browser"]["reason"]})
    rows.append({"id": "S08", "label": "S08 桌面工作空间",
                 "state": workspace["desktop"]["state"],
                 "truth": workspace["desktop"]["truth"],
                 "detail": workspace["desktop"]["reason"]})
    rows.append({"id": "S07", "label": "S07 软件测试",
                 "state": "live" if testing_block.get("available") else "unconfigured",
                 "truth": testing_block.get("truth") or "unavailable",
                 "detail": testing_block.get("reason") or "测试工作台只读模型"})
    rows.append({"id": "S09", "label": "S09 开发协作",
                 "state": "live" if dev_block.get("available") else "unconfigured",
                 "truth": dev_block.get("truth") or "unavailable",
                 "detail": dev_block.get("reason") or "只读快照"})
    # identity.components() already lists the S-series ids; the explicit
    # workspace/testing/dev rows carry the live probe state, so let them win
    # instead of emitting the same service twice.
    merged: dict = {}
    for row in rows:
        merged[row["id"]] = row
    return list(merged.values())


def _settings_block(services) -> dict:
    data = data_root.describe()
    return {
        "channel": CHANNEL,
        "build_id": BUILD_ID,
        "runtime": {
            "version": VERSION,
            "data_root": data.get("root") or "",
            "data_root_state": data.get("state") or "unknown",
            "data_root_mode": data.get("mode") or "production",
            "core_root": str(ROOT).replace("\\", "/"),
            "ui_root": str(ROOT / "ui").replace("\\", "/"),
            "launcher": "start.cmd",
            "admin": "agenthub-admin.cmd",
            "python": sys.version.split()[0],
        },
        "integration": {
            "state": "live", "truth": "live", "mounted": True,
            "unified_endpoint": "/api/v040/model",
            "contract": SCHEMA,
            "legacy_fallback": "/api/l05/*（兼容回退，标注 FIXTURE）",
            "reason": "统一端点由 agenthub_integration.model 从 S02/S03/S07/S09 与 L05 实时投影",
        },
        "security": {
            "loopback": "只绑定 127.0.0.1",
            "session": "GET / 建立 HttpOnly SameSite=Strict 会话",
            "post": "同源 Origin + Content-Type + 会话令牌；审批/授予端点返回 410",
            "page_write": "网页只复制命令，没有批准/预算/执行按钮",
            "data_root": "fail-closed：未设置 AGENTHUB_DATA_DIR 即拒绝启动",
        },
        "authorization": {
            "require_explicit_project_for_online": True,
            "grant": "只在本机 CLI 批准（S03 ticket）",
            "revoke": "本机 CLI 或页面 grant-revoke（已授权范围内）",
            "panel_grant": "禁止：/api/v040 不提供 grant/approve",
            "panel_approve": "禁止：审批端点固定 410 MANUAL_CLI_REQUIRED",
        },
        "ui": {"shortcuts": "Alt+1…8；R 刷新；Esc 关闭", "theme": "dark/light/system",
               "density": "comfortable/compact"},
        "services": services,
    }


def _limitations() -> list:
    return [
        "在线 Worker 全部关闭，预算 0；页面不提供“一键上线”。",
        "S04 模型路由默认未 opt-in，预览返回 BYPASS，不触碰 L01/N05/personal.quota。",
        "S05/S08 是独立本机服务，未启动时显示不可用与启动方法，不伪造在线。",
        "S08 桌面是 SIMULATED_GUEST 合成访客，不是真实 VM 或远程机器。",
        "S03 路径校验是 registry 校验，不是 OS 沙箱。",
        "任务 depends_on / priority 是 plan_metadata，未经 N04 实际调度验证。",
        "S07 正常靶标为 73 通过 + 1 阻断，不按 74/74 宣传。",
        "本构建不含开发 Harness；合成样本数据未随包发行。",
    ]


def build(project: str | None = None) -> dict:
    """Return the unified model.  Read-only; never writes any ledger."""
    tasks_error = ""
    try:
        collection = _task_collection()
        tasks = collection.get("tasks") or []
    except Exception as exc:  # noqa: BLE001
        tasks, tasks_error = [], "%s: %s" % (type(exc).__name__, exc)

    projects, projects_error, _ = _projects_block(tasks)
    current_id = _pick_project(projects, project or "")
    current = next((p for p in projects if p["id"] == current_id), None)

    scoped_tasks = tasks
    if current_id and current:
        alias = _task_alias(current_id)
        scoped_tasks = [t for t in tasks if t.get("project_id") in (alias, current_id)] or tasks

    tasks_block = _tasks_block(scoped_tasks if current_id else tasks, tasks_error)
    ai_block = _ai_block(current)
    workspace_block = _workspace_block()
    testing_block = _testing_block()
    dev_block = _dev_block()
    services = _services_block(workspace_block, testing_block, dev_block)
    settings = _settings_block(services)
    home = _home_block(projects, tasks_block, ai_block, testing_block, dev_block,
                       workspace_block, current_id)

    vision = _version_doc()
    return {
        "schema": SCHEMA,
        "source": "live",
        "truth": "live",
        "source_detail": "统一端点 /api/v040/model ← S02 账本 / S03 项目 / S07 测试 / S09 快照 / L05 事实源",
        "version": VERSION,
        "build_id": BUILD_ID,
        "generated_at": _now(),
        "current_project": current_id,
        "projects": projects,
        "home": home,
        "tasks": tasks_block,
        "ai": ai_block,
        "workspace": workspace_block,
        "testing": testing_block,
        "dev": dev_block,
        "settings": settings,
        "services": services,
        "sections": {
            "testing": {"available": testing_block.get("available", False),
                        "reason": testing_block.get("reason") or ""},
            "dev": {"available": dev_block.get("available", False),
                    "reason": dev_block.get("reason") or ""},
            "projects": {"available": bool(projects), "reason": projects_error},
        },
        "limitations": _limitations(),
        "policy": identity.DEFAULT_POLICY,
        "release_schema": vision.get("schema") or "agenthub.release/1",
        "file_count": vision.get("source_file_count"),
        "rule": "一个产品、一个项目身份、一个任务账本、一个预算权威、一个工作空间网关。",
    }
