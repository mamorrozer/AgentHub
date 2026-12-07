# -*- coding: utf-8 -*-
"""Live view builders.  Every number is read from the reused core or from a
read-only host probe; no placeholder value is emitted in live mode.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import (l05_approval, l05_authz, l05_core as k10_core,
               l05_paths as k10_paths, l05_probe as k10_probe, l05_v030)

APP_VERSION = "0.4.0-preview"
VIEWS = ["home", "ai", "tasks", "workspace", "cost", "files", "history", "settings"]

REASON_TEXT = {
    "OK": "步骤完成",
    "ARTIFACT_MISSING": "声明的产物不存在或哈希不匹配",
    "DEPENDENCY_NOT_SATISFIED": "前置步骤未完成，后置步骤被阻塞",
    "UNCERTAIN": "启动/完成事实不确定，需要人工核对",
    "AUTH_REQUIRED": "客户端未登录或会话上下文缺失",
    "QUOTA_BLOCKED": "预算或客户端额度不足",
    "LOCAL_REGRESSION_FAILED": "本地回归命令失败",
    "TIMEOUT": "步骤执行超时",
    "CLIENT_PERMISSION_REQUIRED": "客户端需要人工确认权限",
    "SEND_FAILED": "派发失败",
}

CLIENT_ROLES = {
    "local": ["requirements", "implement", "tests", "verify", "review", "summarize"],
    "doubao": ["implement", "tests", "review"],
    "antigravity": ["implement", "review"],
    "antigravity-cli": ["implement", "review", "tests"],
    "codex": ["implement"],
    "workbuddy": ["implement", "review"],
    "opencode": ["implement"],
}


def _redact_obj(value):
    if isinstance(value, str):
        return k10_core.redact(value)
    if isinstance(value, list):
        return [_redact_obj(v) for v in value]
    if isinstance(value, dict):
        return {k: _redact_obj(v) for k, v in value.items()}
    return value


def projects() -> list:
    wb = k10_core.mod("workbench")
    doc = wb.list_projects()
    return list(doc.get("projects") or [])


def pick_project(project: str | None = None) -> str:
    listing = projects()
    if project:
        for p in listing:
            if str(p.get("path")) == str(project):
                return str(project)
        raise ValueError("项目不在 L05 授权数据区: %s" % k10_core.redact(project))
    return str(listing[0]["path"]) if listing else ""


def project_view(project: str) -> dict:
    wb = k10_core.mod("workbench")
    return wb.view(project) if project else {}


def _counts(project: str) -> dict:
    if not project:
        return {"total": 0, "completed": 0, "failed": 0, "pending": 0, "running": 0}
    try:
        return project_view(project).get("counts") or {}
    except Exception:  # noqa: BLE001
        return {"total": 0, "completed": 0, "failed": 0, "pending": 0, "running": 0}


def _steps(project: str) -> list:
    try:
        return project_view(project).get("steps") or []
    except Exception:  # noqa: BLE001
        return []


def _step_status(step: dict) -> str:
    status = str(step.get("status") or "UNKNOWN")
    if status == "BLOCKED_BY_DEP":
        return "FAILED"
    return status


def _reason(code: str) -> str:
    code = str(code or "UNKNOWN").upper()
    for key, value in REASON_TEXT.items():
        if code == key:
            return value
    return "原因码 %s（未收录，按核心原值显示）" % code


def _artifacts(project: str) -> list:
    try:
        return k10_core.mod("workbench").all_artifacts(project).get("items") or []
    except Exception:  # noqa: BLE001
        return []


def _catalog():
    try:
        return k10_core.mod("client_catalog").catalog(
            k10_core.load_settings().get("ui_mode") == "advanced" and "deep" or "balanced")
    except Exception:  # noqa: BLE001
        return {"clients": [], "mode": "balanced", "note": "客户端目录读取失败"}


def _client_state(row: dict) -> tuple:
    agent = str(row.get("agent") or "")
    if agent == "local":
        return "connected", "本机确定性执行，离线已验证"
    if row.get("online_verified"):
        return "connected", str((row.get("verification") or {}).get("label") or "在线已验证")
    if row.get("selectable"):
        return "connected_unverified", "认证/能力快照可用，但未完成在线验证"
    if not row.get("installed", True):
        return "unavailable", "未安装"
    status = str(row.get("status") or "UNKNOWN")
    if status in ("QUOTA_BLOCKED",):
        return "blocked", "额度或预算阻塞"
    return "installed_only", "已安装/有历史证据，未在线验证"


def _quota_buckets(project: str) -> dict:
    if not project:
        return {}
    resolved_proj = k10_probe._project_bounds(project)
    proj_arg = (
        str(resolved_proj)
        if resolved_proj is not None
        else (str(Path(project).resolve()) if Path(project).is_absolute() else "")
    )
    if not proj_arg:
        return {}
    try:
        snap = k10_core.mod("quota").snapshot(proj_arg)
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for bucket in snap.get("buckets") or []:
        out.setdefault(bucket.get("client"), {})[bucket.get("role")] = bucket
    return out


def _policy() -> dict:
    try:
        return k10_core.mod("quota").load_policy()
    except Exception:  # noqa: BLE001
        return {}


def _ledger_summary() -> dict:
    try:
        from tools.engineering_ops import cost_ledger
        records, duplicates = cost_ledger.dedupe(cost_ledger.scan(k10_paths.data_dir()))
        summary = cost_ledger.aggregate(records)
        return {"records": len(records), "duplicates": duplicates, "summary": summary,
                "error": ""}
    except Exception as exc:  # noqa: BLE001
        return {"records": 0, "duplicates": 0, "summary": {}, "error": str(exc)}


def _step_metrics() -> dict:
    model_requests = local_launches = 0
    clients = {}
    for entry in projects():
        for step in _steps(str(entry.get("path"))):
            metrics = step.get("metrics") or {}
            model_requests += int(metrics.get("model_requests") or 0)
            local_launches += int(metrics.get("local_launches") or 0)
            agent = str(step.get("agent") or "UNKNOWN")
            row = clients.setdefault(agent, {"requests": 0, "local_launches": 0, "steps": 0})
            row["requests"] += int(metrics.get("model_requests") or 0)
            row["local_launches"] += int(metrics.get("local_launches") or 0)
            row["steps"] += 1
    return {"model_requests": model_requests, "local_launches": local_launches,
            "by_client": clients}


# --------------------------------------------------------------------------
# Views
# --------------------------------------------------------------------------
def home(project: str | None = None) -> dict:
    listing = projects()
    current = pick_project(project)
    view = project_view(current)
    counts = view.get("counts") or {}
    running = 0
    failed = 0
    next_step = None
    alerts = []
    for entry in listing:
        c = entry.get("counts") or {}
        running += int(c.get("running") or 0)
        failed += int(c.get("failed") or 0)
    for step in _steps(current):
        status = _step_status(step)
        if status == "RUNNING":
            running = max(running, 1)
        if status == "PENDING" and next_step is None:
            next_step = {"step_id": step.get("step_id"), "title": step.get("title"),
                         "agent": step.get("agent"), "project": current}
        if status in ("FAILED", "UNCERTAIN"):
            alerts.append({
                "project": current, "step_id": step.get("step_id"),
                "title": step.get("title"), "status": status,
                "reason_code": step.get("reason_code") or "UNKNOWN",
                "reason": _reason(str(step.get("reason_code") or "")),
            })
    catalog_clients = _catalog().get("clients") or []
    selectable = [c for c in catalog_clients if c.get("selectable")]
    ws = k10_probe.workspace_view()
    total = int(counts.get("total") or 0)
    completed = int(counts.get("completed") or 0)
    percent = round(completed * 100.0 / total, 1) if total else 0.0
    cost = cost_view(current)
    return k10_core.envelope(
        "home", "live", "live" if current else "unavailable",
        {"kind": "core", "detail": "workbench.view + client_catalog + host probe"},
        {
            "project": current, "display_name": view.get("display_name") or "未选择项目",
            "goal": view.get("goal") or "", "project_count": len(listing),
            "running": running, "failed": failed, "percent": percent,
            "ai_selectable": len(selectable), "ai_total": len(catalog_clients),
            "workspace_state": ws["overall"],
            "cost_state": (cost.get("summary") or {}).get("tokens_state"),
        },
        {
            "stats": [
                {"id": "projects", "label": "工程", "value": len(listing), "hint": "L05 可见项目"},
                {"id": "running", "label": "运行中", "value": running, "hint": "state RUNNING"},
                {"id": "failed", "label": "全局失败/阻塞", "value": failed, "hint": "全部项目 FAILED / BLOCKED_BY_DEP"},
                {"id": "completion", "label": "当前完成度", "value": percent, "suffix": "%",
                 "hint": "%s / %s 步" % (completed, total)},
                {"id": "ai", "label": "可选 AI", "value": len(selectable),
                 "hint": "共 %d 个客户端；可选 %d" % (len(catalog_clients), len(selectable))},
            ],
            "pipeline": [
                {"id": "ai", "label": "AI", "state": "connected" if selectable else "unavailable",
                 "detail": "%d 个客户端可用，%d 个已在线验证" % (
                     len(selectable), sum(1 for c in catalog_clients if c.get("online_verified")))},
                {"id": "tasks", "label": "任务", "state": "running" if running else "idle",
                 "detail": "%d 步完成 · %d 失败 · %d 待执行" % (
                     completed, int(counts.get("failed") or 0), int(counts.get("pending") or 0))},
                {"id": "workspace", "label": "工作区", "state": ws["overall"], "detail": ws["counts"]},
                {"id": "cost", "label": "成本", "state": (cost.get("summary") or {}).get("tokens_state", "unknown"),
                 "detail": "真实调用 %s 次 · Token %s" % (
                     (cost.get("summary") or {}).get("model_calls"),
                     (cost.get("summary") or {}).get("tokens"))},
            ],
            "next": next_step or {"state": "none", "reason": "没有 PENDING 步骤"},
            "alerts": alerts[:8],
            "artifacts": _verify_artifacts(current)[:6],
            "projects": [
                {"path": p.get("path"), "name": p.get("display_name"), "goal": p.get("goal"),
                 "counts": p.get("counts"), "updated_at": p.get("updated_at")}
                for p in listing
            ],
            "activity": _audit_rows(6),
        },
        capabilities=[
            k10_core.capability("goal", "一句话目标 → 计划", "live" if current else "unavailable",
                                "复用 V14 conversation/planner；本地确定性模板" if current else "尚未创建项目"),
            k10_core.capability("execute", "执行", "live" if current else "unavailable",
                                "Local 子进程真实执行；在线客户端需授权与验证"),
        ],
        limitations=[
            "Local 模板提供需求、真实测试与审查三步；不等于任意代码生成。",
            "没有在线调用证据时，Token/费用保持 UNKNOWN，不按 0 计。",
        ],
    )


def _verify_artifacts(project: str) -> list:
    items = []
    for item in _artifacts(project):
        items.append({
            "project": project, "step_id": item.get("step_id"), "path": item.get("path"),
            "sha256": item.get("sha256"), "bytes": item.get("bytes"),
            "verified": item.get("verified"), "missing": item.get("missing"),
        })
    return items


def _audit_rows(limit: int) -> list:
    return k10_core.read_audit(limit)


def ai_view(project: str | None = None) -> dict:
    current = pick_project(project)
    catalog = _catalog()
    buckets = _quota_buckets(current)
    policy = _policy()
    rows = []
    for row in catalog.get("clients") or []:
        state, reason = _client_state(row)
        agent = str(row.get("agent") or "")
        budget_policy = (policy.get("budgets") or {}).get(agent) or {}
        bucket = (buckets.get(agent) or {}).get("execute") or {}
        auth = row.get("auth") or {}
        rows.append({
            "agent": agent, "label": row.get("label") or agent, "connection": state,
            "state_reason": reason,
            "installed": True if row.get("installed") else "UNKNOWN",
            "version": row.get("version") or "UNKNOWN",
            "executable": "本机已发现（路径已隐藏）" if row.get("executable") not in (None, "", "UNKNOWN") else "UNKNOWN",
            "roles": CLIENT_ROLES.get(agent, ["implement"]),
            "models": [{"id": m.get("raw"), "label": m.get("label"), "allowed": m.get("allowed")}
                       for m in (row.get("models") or [])],
            "auth": {"state": auth.get("state") or "UNKNOWN",
                     "label": auth.get("label") or "UNKNOWN",
                     "evidence": k10_core.redact(auth.get("evidence") or "")},
            "billing": row.get("billing") or {},
            "quota": {
                "execute_limit": bucket.get("limit", budget_policy.get("execute", 0)),
                "spent": bucket.get("spent", "UNKNOWN"),
                "reserved": bucket.get("reserved", "UNKNOWN"),
                "remaining": bucket.get("remaining", "UNKNOWN"),
                "remaining_state": "known" if "remaining" in bucket else "UNKNOWN",
            },
            "online_verified": bool(row.get("online_verified")),
            "verification": row.get("verification") or {},
            "selectable": bool(row.get("selectable")),
            "block_reason": row.get("block_reason") or "",
            "source": row.get("source") or "CAPABILITY_MATRIX",
        })
    modes = k10_core.mod("modes").describe()
    connected = sum(1 for r in rows if r["connection"] == "connected")
    return k10_core.envelope(
        "ai", "live", "live", {"kind": "core", "detail": "client_catalog + quota snapshot"},
        {"total": len(rows), "connected": connected,
         "verified_online": sum(1 for r in rows if r["online_verified"]),
         "blocked": sum(1 for r in rows if r["connection"] in ("blocked", "unavailable")),
         "mode": catalog.get("mode")},
        {"clients": rows, "modes": modes,
         "notes": [
             "“已安装”“已登录”“预算已授权”“在线已验证”是四种独立状态。",
             "面板不读取账号凭据，也不查询第三方账单；额度剩余保持 UNKNOWN 时不会编造数字。",
             "本机可执行文件路径已隐藏，只显示“已发现”。",
         ]},
        capabilities=[
            k10_core.capability("catalog", "客户端目录", "live", "来自 client_integration/configs/clients.json"),
            k10_core.capability("auth", "认证状态", "live" if any(r["auth"]["state"] != "UNKNOWN" for r in rows) else "partial",
                                "认证快照来自能力矩阵；不代表可调用"),
            k10_core.capability("quota", "额度", "partial", "账本 limit/spent/reserved 可读；客户端剩余额度 UNKNOWN"),
            k10_core.capability("online", "在线调用验证", "unavailable",
                                "本轮未派发真实在线请求；需要用户单独批准"),
        ],
        limitations=["没有真实在线派发证据时，任何客户端都不会被标成“在线可用”。"],
    )


def tasks_view(project: str | None = None) -> dict:
    current = pick_project(project)
    view = project_view(current)
    steps = _steps(current)
    failed = []
    running = []
    queued = []
    done = []
    for step in steps:
        status = _step_status(step)
        row = {
            "project": current, "step_id": step.get("step_id"), "title": step.get("title"),
            "agent": step.get("agent"), "role": step.get("role"), "status": status,
            "raw_status": step.get("status"), "attempt": step.get("attempt"),
            "reason_code": step.get("reason_code") or "",
            "reason": _reason(str(step.get("reason_code") or "")) if status != "COMPLETED" else "步骤完成",
            "error": k10_core.redact(step.get("error") or ""),
            "started_at": step.get("started_at"), "finished_at": step.get("finished_at"),
            "elapsed_seconds": step.get("elapsed_seconds"),
            "artifacts": step.get("artifacts") or [],
            "takeover": {
                "available": status == "UNCERTAIN",
                "reason": "仅 UNCERTAIN 步骤允许核心 reconcile"
                if status != "UNCERTAIN" else "可人工核对并接管",
            },
        }
        if status in ("FAILED", "UNCERTAIN"):
            failed.append(row)
        elif status == "RUNNING":
            running.append(row)
        elif status in ("PENDING", "READY"):
            queued.append(row)
        elif status == "COMPLETED":
            done.append(row)
        else:
            queued.append(row)
    parallel = []
    for entry in projects():
        c = entry.get("counts") or {}
        parallel.append({
            "project": entry.get("path"), "name": entry.get("display_name"),
            "goal": entry.get("goal"), "counts": c,
            "active": int(c.get("running") or 0) > 0 or int(c.get("pending") or 0) > 0,
        })
    process = {}
    try:
        process = k10_core.mod("workbench").process_status(current)
    except Exception:  # noqa: BLE001
        pass
    counts = view.get("counts") or {}
    return k10_core.envelope(
        "tasks", "live", "live" if current else "unavailable",
        {"kind": "core", "detail": "state.json + panel process registry"},
        {"project": current, "display_name": view.get("display_name"),
         "running": len(running), "failed": len(failed), "queued": len(queued),
         "completed": len(done), "parallel_limit": (view.get("config") or {}).get("parallel"),
         "process_running": process.get("running")},
        {"current": {"steps": steps, "counts": counts, "control": view.get("control") or {},
                     "process": process, "config": view.get("config") or {}},
         "groups": {"running": running, "failed": failed, "queued": queued, "done": done},
         "parallel": parallel,
         "artifacts": _verify_artifacts(current),
         "reasons": REASON_TEXT},
        capabilities=[
            k10_core.capability("tasks", "任务状态", "live", "唯一权威来源 state.json"),
            k10_core.capability("failure", "失败原因", "live", "reason_code 原值 + 可读解释"),
            k10_core.capability("takeover", "人工接管", "partial", "只有 UNCERTAIN 能 reconcile；其余需重跑/修复"),
            k10_core.capability("parallel", "并行任务", "live", "多项目 counts 汇总"),
        ],
        limitations=["“重跑”会真实启动 Local 子进程；在线客户端仍受授权与验证约束。"],
        actions=[
            {"id": "start", "label": "执行", "path": "/api/k10/execute", "enabled": bool(current)},
            {"id": "pause", "label": "暂停", "path": "/api/k10/task/control", "enabled": bool(current)},
            {"id": "resume", "label": "继续", "path": "/api/k10/task/control", "enabled": bool(current)},
            {"id": "stop", "label": "停止", "path": "/api/k10/task/control", "enabled": bool(current)},
        ],
    )


def workspace_view() -> dict:
    data = k10_probe.workspace_view()
    return k10_core.envelope(
        "workspace", "live", "partial", {"kind": "probe",
                                         "detail": "L01-L04 endpoint health + managed session registry"},
        {"overall": data["overall"], **data["counts"]},
        {"environments": data["environments"], "screenshot": data["screenshot"],
         "k_services": data["k_services"], "l_services": data["l_services"],
         "host": data["host"],
         "sessions": {
             "registered": len(k10_probe.load_sessions()),
             "authorized": sum(1 for s in k10_probe.load_sessions() if s.get("authorized")),
             "note": "只有登记且工作空间属于 L05 授权项目的会话才可用；不探测外部浏览器 CDP。",
         }},
        capabilities=[
            k10_core.capability("probe", "接口探测", "live", "只探测回环 L01-L04 endpoint"),
            k10_core.capability("session", "托管会话", "partial",
                                "Browser/VM/Computer Use 无托管会话即不可用"),
            k10_core.capability("screenshot", "授权截图", "partial",
                                "只服务授权工作空间内的文件；不截取本机桌面"),
            k10_core.capability("vm", "VM / AI Desktop", "unavailable",
                                "未登记托管会话；不启动、不操作虚拟机"),
        ],
        limitations=[
            "Browser 与 VM 没有 Local Bridge 托管会话时保持 unavailable。",
            "不探测 9222/9223/9224 等外部浏览器调试端口。",
        ],
    )


def cost_view(project: str | None = None) -> dict:
    current = pick_project(project)
    metrics = _step_metrics()
    ledger = _ledger_summary()
    summary = ledger.get("summary") or {}
    totals = summary.get("totals") or {}
    tokens_known = int(summary.get("usage_known_attempts") or 0) > 0
    model_calls = metrics["model_requests"]
    tokens = totals.get("total_tokens") if tokens_known else ("UNKNOWN" if model_calls else 0)
    tokens_state = "observed" if tokens_known else ("UNKNOWN" if model_calls else "known_zero_local")
    pricing = k10_core.read_json(k10_paths.pricing_path(), {})
    estimate = "UNKNOWN"
    estimate_state = "UNKNOWN"
    if isinstance(tokens, int) and tokens == 0 and model_calls == 0:
        estimate, estimate_state = 0.0, "known_zero_local"
    elif isinstance(tokens, int) and tokens_known:
        rate = float(pricing.get("default_per_1k_tokens") or 0)
        estimate, estimate_state = round(tokens / 1000.0 * rate, 4), "estimated"
    snapshot_buckets = _quota_buckets(current)
    policy = _policy()
    rows = []
    for client, roles in (policy.get("budgets") or {}).items():
        for role in ("execute", "plan", "review"):
            bucket = (snapshot_buckets.get(client) or {}).get(role) or {}
            limit = int(bucket.get("limit", roles.get(role, 0)) or 0)
            spent = bucket.get("spent", "UNKNOWN")
            rows.append({
                "client": client, "role": role, "limit": limit, "spent": spent,
                "reserved": bucket.get("reserved", "UNKNOWN"),
                "remaining": bucket.get("remaining", "UNKNOWN"),
                "state": "shared_budget" if limit < 0 else ("known" if "spent" in bucket else "no_ledger"),
            })
    by_client = metrics["by_client"]
    unknown_clients = [c for c in (policy.get("budgets") or {})
                       if c not in by_client and c != "local"]
    return k10_core.envelope(
        "cost", "live", "partial", {"kind": "core+ledger",
                                    "detail": "quota snapshot + engineering_ops cost_ledger"},
        {"model_calls": model_calls, "local_launches": metrics["local_launches"],
         "tokens": tokens, "tokens_state": tokens_state,
         "estimate": estimate, "estimate_state": estimate_state,
         "ledger_records": ledger.get("records"), "unknown_clients": len(unknown_clients),
         "currency": pricing.get("currency") or "CNY"},
        {"kpis": [
            {"id": "calls", "label": "真实模型调用", "value": model_calls, "state": "live",
             "hint": "来自步骤 metrics.model_requests；Local 启动 %d 次不计模型调用" % metrics["local_launches"]},
            {"id": "tokens", "label": "Token（观测）", "value": tokens, "state": tokens_state,
             "hint": "只有 run-result/client-report 里的 usage 才算观测值"},
            {"id": "cost", "label": "模型估算费用", "value": estimate, "state": estimate_state,
             "hint": "按 %s/1K tokens 的配置假设；不是账单" % (pricing.get("default_per_1k_tokens", "UNKNOWN"))},
            {"id": "billing", "label": "实际账单", "value": "UNKNOWN", "state": "unavailable",
             "hint": "未接入供应商账单；不伪造金额"},
            {"id": "budget", "label": "项目预算", "value": (project_view(current).get("budget") or {}).get("max", 0),
             "state": "live", "hint": "启动预算，不等于模型调用次数"},
        ],
        "split": {
            "worker_usage": {
                "state": "observed" if model_calls else "known_zero_local",
                "model_calls": model_calls, "local_launches": metrics["local_launches"],
                "tokens": tokens, "tokens_state": tokens_state,
                "source": "core.state.json steps[].metrics + attempts[].usage",
            },
            "model_estimate": {
                "state": estimate_state, "amount": estimate,
                "currency": pricing.get("currency") or "CNY",
                "basis": "local price assumption %.4f / 1K tokens" % float(
                    pricing.get("default_per_1k_tokens") or 0),
                "source": "config/l05_pricing.json（估算，不是账单）",
            },
            "actual_billing": {
                "state": "unavailable", "amount": "UNKNOWN", "currency": pricing.get("currency") or "CNY",
                "source": "未接入供应商账单接口",
            },
            "guard": "Fixture 数据在任何情况下都不会写入 usage / ledger / billing。",
        },
        "approvals": l05_approval.list_requests(),
        "by_client": rows,
        "usage_by_client": [{"client": k, **v} for k, v in by_client.items()],
        "ledger": {"records": ledger.get("records"), "duplicates": ledger.get("duplicates"),
                   "coverage": summary.get("coverage", 0.0), "error": k10_core.redact(ledger.get("error") or "")},
        "unknown": {"clients": unknown_clients,
                    "note": "没有观测数据的客户端保持 UNKNOWN；不按 0 计，也不估算额度。"},
        "pricing": {"config": pricing, "note": "估算仅用于预览，不替代供应商账单。"},
        },
        capabilities=[
            k10_core.capability("calls", "调用次数", "live", "步骤 metrics + 账本"),
            k10_core.capability("tokens", "Token", "partial", "有 usage 才显示；否则 UNKNOWN"),
            k10_core.capability("budget", "预算", "live", "SQLite 账本 limit/spent/reserved"),
            k10_core.capability("billing", "供应商账单", "unavailable", "不读取第三方账单"),
        ],
        limitations=["估算费用依赖本地价格假设，不能当作真实账单。", "无 usage 的调用永远显示 UNKNOWN。"],
    )


def files_view() -> dict:
    wb = k10_core.mod("workbench")
    listing = wb.list_projects().get("projects") or []
    rows = []
    for entry in listing:
        path = str(entry.get("path"))
        auth = l05_authz.auth_state(path)
        rows.append({
            "project": path, "name": entry.get("display_name"),
            "authorized": auth.get("state") != "revoked",
            "visible": True,
            "auth_state": auth.get("state"),
            "auth_reason": auth.get("reason"),
            "auth_source": auth.get("policy_source"),
            "revoked": bool(auth.get("revoked")),
            "read_scope": [path],
            "write_scope": ["%s/.agenthub_personal" % path, "%s/results" % path],
            "updated_at": entry.get("updated_at"),
            "counts": entry.get("counts"),
            "grant_source": "core.authorization project policy",
        })
    services = k10_probe.probe_services()
    file_service = next((s for s in services if s["id"] in ("AUTHZ", "L03")), None)
    return k10_core.envelope(
        "files", "live", "partial", {"kind": "core.authorization",
                                     "detail": "load_project_policy + evaluate(panel/execute)"},
        {"projects": len(rows), "authorized": sum(1 for r in rows if r["authorized"]),
         "revoked": sum(1 for r in rows if r["revoked"]),
         "file_service": file_service["state"] if file_service else "core.authorization"},
        {"projects": rows,
         "revoke": {"available": True, "scope": "core_authorization",
                    "law": "写入项目级 worker_policy 后立即调用 authorization.evaluate 复核",
                    "reason": "撤销经由实际授权层生效，不是面板隐藏；不修改系统 ACL"},
         "read_only": ["项目目录之外一律拒绝", "产物预览/下载只允许项目内相对路径",
                       "不读取账号凭据与系统目录"],
         "audit": k10_core.read_audit(30),
         "core_events": _core_events(10),
         },
        capabilities=[
            k10_core.capability("registry", "已授权工程", "live", "workbench 项目注册表"),
            k10_core.capability("revoke", "撤销项目授权", "live",
                                "核心 authorization 项目策略 + evaluate 复核"),
            k10_core.capability("acl", "系统 ACL", "unavailable",
                                "L05 不直接改写 Windows ACL；如配置 AUTHZ 服务则委托"),
            k10_core.capability("audit", "访问日志", "live", "L05 audit + 项目 events"),
        ],
        limitations=["撤销会真实改变该项目的 Worker 授权判定；恢复需使用撤销前备份。"],
    )


def _core_events(limit: int) -> list:
    out = []
    for entry in projects():
        path = str(entry.get("path"))
        try:
            doc = k10_core.mod("workbench").events(path, limit)
        except Exception:  # noqa: BLE001
            continue
        for event in (doc.get("events") or [])[-limit:]:
            out.append({"project": path, "kind": event.get("kind"),
                        "at": event.get("at") or event.get("ts"),
                        "step": event.get("step_id")})
    return out[-limit:][::-1]


def history_view(project: str | None = None) -> dict:
    current = pick_project(project)
    sessions_doc = {}
    try:
        sessions_doc = k10_core.mod("sessions").list_sessions(current)
    except Exception as exc:  # noqa: BLE001
        sessions_doc = {"sessions": [], "error": str(exc)}
    records = []
    try:
        records = k10_core.mod("memory").recall(current, "", limit=12).get("records") or []
    except Exception:  # noqa: BLE001
        pass
    handoffs = sorted((k10_paths.state_dir() / "handoffs").glob("*.md"), reverse=True)[:5] \
        if (k10_paths.state_dir() / "handoffs").is_dir() else []
    view = project_view(current)
    return k10_core.envelope(
        "history", "live", "live" if current else "unavailable",
        {"kind": "core", "detail": "v14 sessions + memory + project state"},
        {"project": current, "sessions": len(sessions_doc.get("sessions") or []),
         "memory_records": len(records), "handoffs": len(handoffs),
         "counts": view.get("counts")},
        {"sessions": sessions_doc.get("sessions") or [],
         "memory": records,
         "handoff": {
             "available": True,
             "preview": _handoff_preview(current),
             "existing": [{"name": p.name, "path": str(p)} for p in handoffs],
         },
         "timeline": _timeline(current),
         },
        capabilities=[
            k10_core.capability("sessions", "项目会话", "live", "v14 sessions"),
            k10_core.capability("resume", "任务接续", "live", "sessions.resume 读取草稿与状态"),
            k10_core.capability("handoff", "精简交接", "live", "L05 生成 Markdown，不修改核心状态"),
        ],
        limitations=["交接文档由 L05 生成，内容来自 state/session；不是模型总结。"],
    )


def _handoff_preview(project: str) -> str:
    view = project_view(project)
    steps = _steps(project)
    lines = ["# L05 交接 · %s" % (view.get("display_name") or "未命名"),
             "", "- 项目：`%s`" % project, "- 目标：%s" % (view.get("goal") or "UNKNOWN"),
             "- 完成度：%s" % ((view.get("counts") or {}).get("completed"),),
             "", "## 步骤"]
    for step in steps:
        lines.append("- %s %s：%s（%s）" % (
            step.get("step_id"), step.get("title"), step.get("status"),
            step.get("reason_code") or "OK"))
    return "\n".join(lines)


def _timeline(project: str) -> list:
    try:
        events = k10_core.mod("workbench").events(project, 20).get("events") or []
    except Exception:  # noqa: BLE001
        return []
    return [{"kind": e.get("kind"), "at": e.get("at") or e.get("ts"),
            "step": e.get("step_id")} for e in events][::-1]


def settings_view(project: str | None = None) -> dict:
    current = pick_project(project)
    settings = k10_core.load_settings()
    modes = k10_core.mod("modes").describe()
    routing = k10_core.mod("routing").describe_matrix()
    try:
        auth_policy = k10_core.mod("authorization").load_global_policy()
        auth_policy["policy_file"] = k10_core.redact(
            str(k10_core.mod("authorization").POLICY_PATH))
    except Exception as exc:  # noqa: BLE001
        auth_policy = {"error": str(exc)}
    services = k10_probe.probe_services()
    view = project_view(current)
    return k10_core.envelope(
        "settings", "live", "live",
        {"kind": "core+config", "detail": "runtime + authorization + L01-L04 endpoints"},
        {"ui_mode": settings.get("ui_mode"), "mode": modes.get("default_mode"),
         "l_services": len(services),
         "authorization_deny_unknown": bool(auth_policy.get("require_explicit_project_for_online"))},
        {"ui": settings,
         "runtime": {"version": APP_VERSION,
                     "python": __import__("sys").version.split()[0],
                     "data_root": k10_core.redact(k10_paths.data_dir()),
                     "core_root": k10_core.redact(str(k10_paths.core_dir())),
                     "core_mode": "唯一增强版 Core（只读引用）"},
         "modes": modes,
         "routing": routing,
         "authorization": {
             "policy": auth_policy,
             "grant_api": ("申请只登记 pending；只能由本机控制台的 "
                           "agenthub-admin.cmd budget-approve 原子提交账本"),
             "revoke_api": "核心项目授权策略 + K07 PolicyStore + authorization.evaluate 复核",
             "panel_grant_endpoint": "REMOVED_410",
             "panel_approval_endpoint": "REMOVED_410",
         },
         "security": {
             "bind": "127.0.0.1 only",
             "origin": "POST 必须同源 Origin + Sec-Fetch-Site",
             "session": "HttpOnly SameSite=Strict cookie + X-L05-Token",
             "body_limit": 65536,
             "project_scope": "只允许 data/projects 下已初始化项目",
             "fixture": "独立数据源；不读核心、不写账本",
         },
         "features": [
             {"id": "basic", "label": "普通模式", "state": "live", "detail": "默认低密度界面"},
             {"id": "advanced_dag", "label": "高级 DAG", "state": "experimental",
              "detail": "只读展示 state.steps；编辑仍走核心 Panel/CLI"},
             {"id": "model_routing", "label": "模型路由", "state": "read_only",
              "detail": "展示 routing matrix；不写入核心配置"},
             {"id": "grant", "label": "预算审批", "state": "live",
              "detail": "统一用户审批后调用 quota.grant；无直接授予接口"},
             {"id": "l01_l04", "label": "L01–L04 联调", "state": "partial",
              "detail": "L01/L04 由核心事实源；L02/L03 无托管会话时保持不可用"},
         ],
         "advanced_dag": {"project": current, "steps": _steps(current)} if current else {"steps": []},
         "l_services": services,
         },
        capabilities=[
            k10_core.capability("ui_mode", "普通/高级界面", "live", "L05 自有 UI 设置"),
            k10_core.capability("dag", "高级 DAG", "experimental", "只读展示"),
            k10_core.capability("routing", "模型路由", "read_only", "不写入核心配置"),
            k10_core.capability("grant", "预算审批", "manual_cli",
                                "request + 本机控制台原子 approval；面板接口 410"),
        ],
        limitations=["L05 不修改核心 authorization_policy.json、quota SQLite 结构或调度逻辑。"],
    )


def _capability_matrix(name: str, project: str | None) -> list:
    services = {s["id"]: s for s in k10_probe.probe_services()}
    sessions = k10_probe.load_sessions()
    computer = any(s.get("kind") == "computer" and s.get("authorized") for s in sessions)
    browser = any(s.get("kind") == "browser" and s.get("authorized") for s in sessions)
    vm = any(s.get("kind") == "vm" and s.get("authorized") for s in sessions)
    l01 = k10_probe.l01_worker_snapshot(project) if project else {"counts": {}}
    l03 = services.get("L03") or {}
    l02 = services.get("L02") or {}
    l02_bundled = (k10_paths.L05_ROOT / "workspace" / "l02_bridge" / "gateway.py").is_file()
    l03_bundled = (k10_paths.L05_ROOT / "tools" / "l03" / "src" / "gateway.mjs").is_file()
    return [
        {"id": "L01", "label": "Worker 能力与状态", "state": "live",
         "source": "core.client_catalog + authorization + quota",
         "detail": "客户端 %s · 可选 %s · 授权通过 %s；不派发请求" % (
             (l01.get("counts") or {}).get("total", "UNKNOWN"),
             (l01.get("counts") or {}).get("selectable", "UNKNOWN"),
             (l01.get("counts") or {}).get("policy_allowed", "UNKNOWN"))},
        {"id": "L02", "label": "Workspace / Computer Use",
         "state": "live" if (computer or vm) else ("ready_manual" if l02_bundled else "unavailable"),
         "source": l02.get("state") or "managed_session_registry",
         "detail": ("已登记托管会话" if (computer or vm) else
                    ("L02 bridge 已随发行捆绑；按需启动，未自动常驻" if l02_bundled else
                     "无托管 Computer Use / VM 会话；保持不可用"))},
        {"id": "L03", "label": "Browser / Local Bridge",
         "state": "live" if browser else ("ready_mcp" if l03_bundled else
                                          ("unavailable" if l03.get("state") in
                                           ("unconfigured", "unreachable", "rejected", "error")
                                           else l03.get("state") or "unavailable")),
         "source": l03.get("state") or "local_bridge",
         "detail": ("已登记托管浏览器会话" if browser else
                    ("L03 MCP + Browser + LocalBridge 已捆绑；由 Controller MCP 拉起" if l03_bundled else
                     (l03.get("detail") or "未配置 Local Bridge；不探测外部浏览器 CDP")))},
        {"id": "L04", "label": "协作调度 / 成本画像", "state": "live",
         "source": "core.workbench.state + engineering_ops.cost_ledger",
         "detail": "任务进度与控制来自真实 Controller；成本三账分离"},
        {"id": "L05", "label": "综合控制台", "state": "live",
         "source": "this panel (UI bridge only)",
         "detail": "八页界面复用 K10；不持有第二套核心源码"},
    ]


def decorate(name: str, data: dict, project: str | None = None) -> dict:
    project = project or str((data.get("summary") or {}).get("project") or "")
    data["schema"] = "agenthub.l05.view/1"
    data.setdefault("blocks", {})["l05"] = {
        "matrix": _capability_matrix(name, project),
        "guard": "fixture:false；本块所有数值来自 LIVE 事实源或明确 UNKNOWN",
        "session_registry": {
            "registered": len(k10_probe.load_sessions()),
            "authorized": sum(1 for s in k10_probe.load_sessions() if s.get("authorized")),
        },
    }
    live = ["core.workbench.state.json", "core.client_catalog", "core.authorization",
            "core.quota(snapshot)", "engineering_ops.cost_ledger"]
    unavailable = ["provider_billing", "managed_desktop_capture"]
    estimated = []
    if name == "cost":
        estimated = ["config/l05_pricing.json"]
        unavailable += ["actual_billing"]
    if name == "workspace":
        live = ["L01-L04 endpoint health", "managed session registry"]
        unavailable = ["external_browser_cdp", "unmanaged_desktop_capture"]
    if name == "files":
        live = ["core.authorization.load_project_policy", "core.authorization.evaluate"]
        unavailable = ["windows_acl"]
    data["provenance"] = k10_core.provenance("live", live, estimated, unavailable)
    if name == "ai" and project:
        data["blocks"]["l01"] = k10_probe.l01_worker_snapshot(project)
    if name == "tasks":
        view = project_view(project) if project else {}
        try:
            process = k10_core.mod("workbench").process_status(project) if project else {}
        except Exception:  # noqa: BLE001
            process = {}
        data["blocks"]["controller"] = {
            "source": "core.state.json（唯一权威任务状态）",
            "control": view.get("control") or {},
            "process": process,
            "failure_rule": "FAILED / UNCERTAIN 的 reason_code 与 error 原样来自 state.json",
            "counts": view.get("counts") or {},
        }
    if name == "cost":
        data["blocks"]["l05_cost"] = {
            "three_ledgers": ["worker_usage", "model_estimate", "actual_billing"],
            "rule": "真实 Worker 使用量、模型估算费用、实际账单不得合并成一个数字。",
        }
    if name == "files":
        data["blocks"]["l05_authz"] = {
            "scope": "core_authorization",
            "note": "撤销/恢复均调用核心授权层；不提供面板级隐藏。",
        }
    # ---- v0.3.0 N-series blocks (read-only) -------------------------------
    try:
        if name == "home":
            data["blocks"]["v030_runtime"] = l05_v030.runtime_block()
        if name == "settings":
            data["blocks"]["v030_runtime"] = l05_v030.runtime_block()
            data["blocks"]["v030_clients"] = l05_v030.clients_block()
        if name == "ai":
            data["blocks"]["v030_clients"] = l05_v030.clients_block()
        if name == "tasks":
            data["blocks"]["v030_tasks"] = l05_v030.tasks_block()
        if name == "workspace":
            data["blocks"]["v030_workflows"] = l05_v030.workflows_block()
        if name == "cost":
            data["blocks"]["v030_cost"] = l05_v030.cost_mode_block(project or None)
    except Exception as exc:  # noqa: BLE001 - a bridge must never break a view
        data["blocks"]["v030_error"] = {"state": "error",
                                        "detail": "%s: %s" % (type(exc).__name__, exc)}
    return data


def view(name: str, project: str | None = None) -> dict:
    if name not in VIEWS:
        raise KeyError("未知视图: %s" % name)
    if name == "home":
        data = home(project)
    elif name == "ai":
        data = ai_view(project)
    elif name == "tasks":
        data = tasks_view(project)
    elif name == "workspace":
        data = workspace_view()
    elif name == "cost":
        data = cost_view(project)
    elif name == "files":
        data = files_view()
    elif name == "history":
        data = history_view(project)
    else:
        data = settings_view(project)
    return decorate(name, data, project)


def bootstrap(state_token: str = "") -> dict:
    settings = k10_core.load_settings()
    listing = projects()
    current = str(listing[0]["path"]) if listing else ""
    services = k10_probe.probe_services()
    l02_bundled = (k10_paths.L05_ROOT / "workspace" / "l02_bridge" / "gateway.py").is_file()
    l03_bundled = (k10_paths.L05_ROOT / "tools" / "l03" / "src" / "gateway.mjs").is_file()
    decorated = []
    for service in services:
        service = dict(service)
        if service.get("id") == "L02" and l02_bundled and service.get("state") == "unconfigured":
            service["state"] = "ready_manual"
            service["detail"] = "L02 合成 Workspace 已随发行捆绑；实验性，按需启动，未验收真实 VM"
        if service.get("id") == "L03" and l03_bundled and service.get("state") == "unconfigured":
            service["state"] = "ready_mcp"
            service["detail"] = "L03 MCP + Browser + LocalBridge 已随发行捆绑；实验性，由 Controller MCP 拉起"
        decorated.append(service)
    return {
        "schema": "agenthub.l05.bootstrap/1",
        "version": APP_VERSION,
        "mode": "live",
        "data_state": "live",
        "generated_at": k10_core.now_iso(),
        "views": VIEWS,
        "settings": settings,
        "projects": listing,
        "current": current,
        "services": decorated,
        "security": {"state_token": state_token, "token_header": "X-L05-Token",
                     "origin_required": True, "session_cookie": "l05_session"},
        "approval": {"owner": l05_approval.owner_name(),
                     "pending": len(l05_approval.list_requests().get("pending") or []),
                     "channel": "manual-cli", "panel_endpoint": "REMOVED_410"},
        "runtime": {"python": __import__("sys").version.split()[0],
                    "data_root": k10_core.redact(k10_paths.data_dir()),
                    "core_root": k10_core.redact(str(k10_paths.core_dir()))},
        "limitations": [
            "L02 / L03 已随发行捆绑但为实验性；没有托管会话时不自动常驻。",
            "没有在线调用证据时，Token / 费用保持 UNKNOWN。",
        ],
    }


