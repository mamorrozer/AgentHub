# -*- coding: utf-8 -*-
"""Offline benchmark: recompute from records that already exist.

Rules:

* never send a model request to prove a saving;
* every count is labelled ``HISTORICAL_RECOMPUTE`` (a number derived from
  stored records) or ``SIMULATED`` (a counterfactual replay of the policy over
  the same task description);
* money stays ``UNKNOWN``; no fixed saving percentage is produced.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import buckets, context, labels, policy as policy_mod, roles

SCHEMA = "agenthub.cost_mode.benchmark/1"


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return default


def _quota_dbs(root: Path) -> list:
    return sorted(root.rglob("quota.sqlite3"))


def scan_quota(root: Path) -> dict:
    databases, totals = [], {"buckets": 0, "alias_buckets": 0,
                             "reservations": 0, "model_reservations": 0,
                             "committed": 0, "released": 0,
                             "tokens_reported": 0, "tokens_unknown_rows": 0}
    for db in _quota_dbs(root):
        item = {"path": str(db.relative_to(root)), "buckets": [],
                "reservations": 0, "usage_rows": 0, "tokens_reported": 0,
                "tokens_unknown_rows": 0, "error": None}
        try:
            conn = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True)
            conn.row_factory = sqlite3.Row
            try:
                for row in conn.execute(
                        'SELECT client, role, "limit", spent, reserved FROM quota_buckets'):
                    entry = dict(row)
                    item["buckets"].append(entry)
                    totals["buckets"] += 1
                    if str(entry["client"]).lower() in buckets.DEFAULT_ALIASES:
                        totals["alias_buckets"] += 1
                for row in conn.execute(
                        "SELECT state, operation_kind, consumes_quota FROM reservations"):
                    item["reservations"] += 1
                    totals["reservations"] += 1
                    if int(row["consumes_quota"] or 0):
                        totals["model_reservations"] += 1
                    if row["state"] == "COMMITTED":
                        totals["committed"] += 1
                    elif row["state"] == "RELEASED":
                        totals["released"] += 1
                for row in conn.execute(
                        "SELECT usage_status, input_tokens, output_tokens, "
                        "cache_read_tokens, cache_write_tokens FROM usage_records"):
                    item["usage_rows"] += 1
                    if row["usage_status"] == "REPORTED":
                        item["tokens_reported"] += sum(int(row[key] or 0) for key in
                                                       ("input_tokens", "output_tokens",
                                                        "cache_read_tokens",
                                                        "cache_write_tokens"))
                        totals["tokens_reported"] += sum(int(row[key] or 0) for key in
                                                         ("input_tokens", "output_tokens",
                                                          "cache_read_tokens",
                                                          "cache_write_tokens"))
                    else:
                        item["tokens_unknown_rows"] += 1
                        totals["tokens_unknown_rows"] += 1
            finally:
                conn.close()
        except sqlite3.Error as exc:
            item["error"] = "SQLITE_%s" % type(exc).__name__
        databases.append(item)
    return {"schema": SCHEMA + ".quota", "databases": databases, "totals": totals,
            "basis": labels.HISTORICAL_RECOMPUTE}


def scan_launches(root: Path) -> dict:
    facts = []
    for path in sorted(root.rglob("launch_fact.json")):
        fact = _read_json(path, {})
        facts.append({"path": str(path.relative_to(root)),
                      "launch_id": fact.get("launch_id"),
                      "task_id": fact.get("task_id"),
                      "started": bool(fact.get("started")),
                      "test_only": bool(fact.get("test_only")),
                      "started_at": fact.get("started_at")})
    started = [f for f in facts if f["started"]]
    productive = [f for f in started if not f["test_only"]]
    return {"schema": SCHEMA + ".launches", "facts": len(facts),
            "started": len(started), "test_only": sum(1 for f in started
                                                      if f["test_only"]),
            "productive": len(productive),
            "unique_tasks": len({f["task_id"] for f in started if f["task_id"]}),
            "detail": facts, "basis": labels.MEASURED,
            "note": ("OS-level launch receipts only; a launch is not a model request; "
                     "test_only receipts are kept separate from production ones")}


def scan_plans(root: Path) -> dict:
    plans = []
    for path in sorted(root.rglob("l04/plans/current.json")):
        doc = _read_json(path, {})
        plan = doc.get("plan") or {}
        workflow = doc.get("workflow") or {}
        plans.append({
            "path": str(path.relative_to(root)),
            "plan_id": plan.get("plan_id"),
            "route": plan.get("route"),
            "model_calls": plan.get("model_calls"),
            "mode": plan.get("mode"),
            "steps": len(plan.get("steps") or []),
            "task": workflow.get("task") or {},
            "clients": [c.get("client") for c in workflow.get("clients") or []
                        if isinstance(c, dict)],
        })
    return {"schema": SCHEMA + ".plans", "plans": plans,
            "basis": labels.HISTORICAL_RECOMPUTE}


def scan_sessions(root: Path) -> dict:
    indexes = []
    for path in sorted(root.rglob("session_index.json")) + sorted(
            root.rglob("client_sessions.json")):
        doc = _read_json(path, {})
        entries = doc.get("entries") or []
        if not isinstance(entries, list):
            continue
        indexes.append({"path": str(path.relative_to(root)), "entries": len(entries),
                        "clients": sorted({str(e.get("client_id") or "") for e in entries
                                           if isinstance(e, dict)})})
    duplicates = []
    for item in indexes:
        path = root / item["path"]
        doc = _read_json(path, {})
        by_id = {}
        for entry in doc.get("entries") or []:
            if not isinstance(entry, dict) or not entry.get("session_id"):
                continue
            if buckets.bucket_for(entry.get("client_id")) != "codex":
                continue
            by_id.setdefault(entry["session_id"], set()).add(
                str(entry.get("client_id")).lower())
        for sid, clients in by_id.items():
            if len(clients) > 1:
                duplicates.append({"path": item["path"], "session_id": sid,
                                   "clients": sorted(clients)})
    return {"schema": SCHEMA + ".sessions", "indexes": indexes,
            "codex_identity_duplicates": duplicates,
            "basis": labels.HISTORICAL_RECOMPUTE}


def scan_memory(root: Path, policy: dict) -> dict:
    """Measure, in characters only, what an on-demand memory read would copy."""
    rows = []
    for path in sorted(root.rglob("memory.json")):
        parts = path.parts
        if ".agenthub_personal" not in parts:
            continue
        idx = parts.index(".agenthub_personal")
        project = Path(*parts[:idx])
        try:
            document = _read_json(path, {}) or {}
            need = str((document.get("goal") or {}).get("text") or "")[:40]
            sliced = context.memory_slice(
                project, need=need,
                max_chars=int((policy.get("context") or {}).get("max_memory_chars") or 2400))
        except Exception:  # noqa: BLE001 - a broken memory file is not a failure
            continue
        if not sliced.get("available"):
            continue
        rows.append({"path": str(path.relative_to(root)),
                     "full_chars": int(sliced.get("full_chars") or 0),
                     "slice_chars": int(sliced.get("chars") or 0),
                     "saved_chars_proxy": int(sliced.get("saved_chars_proxy") or 0)})
    full = sum(r["full_chars"] for r in rows)
    packed = sum(r["slice_chars"] for r in rows)
    return {
        "schema": SCHEMA + ".memory",
        "files": len(rows),
        "full_chars": full,
        "slice_chars": packed,
        "saved_chars_proxy": max(0, full - packed),
        "ratio_proxy": round((full - packed) / float(full), 4) if full else 0.0,
        "basis": labels.CHARS_PROXY,
        "token_savings": labels.UNKNOWN,
        "detail": rows,
        "note": ("character proxy only; no tokenizer was run, so no token or money "
                 "claim follows from this ratio"),
    }


def replay(plans: dict, policy: dict) -> dict:
    """Counterfactual: same task description, N05 shape."""
    cases = []
    old_total = new_total = 0
    for plan in plans.get("plans") or []:
        task = dict(plan.get("task") or {})
        task.setdefault("task_id", plan.get("plan_id"))
        shape = roles.plan_shape(task, policy)
        old_calls = int(plan.get("model_calls") or 0)
        new_calls = int(shape.get("model_calls") or 0)
        old_total += old_calls
        new_total += new_calls
        cases.append({
            "plan_id": plan.get("plan_id"),
            "route_before": plan.get("route"),
            "model_calls_before": old_calls,
            "model_calls_after": new_calls,
            "role_after": shape.get("role"),
            "workers_after": shape.get("workers"),
            "plan_skipped_after": shape.get("plan_skipped"),
            "review_skipped_after": shape.get("review_skipped"),
            "delta_calls": new_calls - old_calls,
        })
    return {
        "schema": SCHEMA + ".replay",
        "cases": cases,
        "model_calls_before": old_total,
        "model_calls_after": new_total,
        "delta_calls": new_total - old_total,
        "basis": labels.SIMULATED,
        "note": ("counterfactual over stored task descriptions; it is not a measured "
                 "saving and the historical plans are already single-worker where shown"),
    }


def run(baseline_root, *, policy, out_dir) -> dict:
    root = Path(baseline_root).resolve()
    quota = scan_quota(root)
    launches = scan_launches(root)
    plans = scan_plans(root)
    sessions = scan_sessions(root)
    memory = scan_memory(root, policy)
    replay_result = replay(plans, policy)
    result = {
        "schema": SCHEMA,
        "baseline_root": str(root),
        "measured_at": datetime.now(timezone.utc).isoformat(),
        "policy": {"roles": {name: (policy.get("roles") or {}).get(name, {}).get("client")
                             for name in policy_mod.ROLE_NAMES}},
        "quota": quota,
        "launches": launches,
        "plans": plans,
        "sessions": sessions,
        "memory": memory,
        "replay": replay_result,
        "headline": {
            "launches_measured": launches["started"],
            "launches_productive": launches["productive"],
            "model_reservations": quota["totals"]["model_reservations"],
            "tokens_reported": quota["totals"]["tokens_reported"],
            "tokens_unknown_rows": quota["totals"]["tokens_unknown_rows"],
            "bucket_rows": quota["totals"]["buckets"],
            "alias_bucket_rows": quota["totals"]["alias_buckets"],
            "codex_identity_duplicates": len(sessions["codex_identity_duplicates"]),
            "memory_files": memory["files"],
            "memory_full_chars": memory["full_chars"],
            "memory_slice_chars": memory["slice_chars"],
            "memory_ratio_proxy": memory["ratio_proxy"],
            "replay_model_calls_before": replay_result["model_calls_before"],
            "replay_model_calls_after": replay_result["model_calls_after"],
            "money": labels.UNKNOWN,
        },
        "claims": {
            "fixed_saving_percentage": "NOT_CLAIMED",
            "reason": ("no provider bill and no token report exist for the historical "
                       "runs; only exact record counts and a labelled replay are shown"),
        },
        "limits": {
            "sends_model_requests": False,
            "reads_only_existing_files": True,
            "writes_only_report": True,
        },
        "caveats": [
            "historical launch receipts are marked test_only; productive launch count is 0",
            "no provider invoice was imported, so bill stays UNKNOWN",
            "the fixture quota databases hold bucket rows; absence of reservation rows "
            "is reported as 0 records, not as a zero bill",
            "local test runs add fresh test_only receipts under workers/runs/launches; "
            "they are excluded from the productive count",
        ],
    }
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "BENCHMARK.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "BENCHMARK.md").write_text(to_markdown(result), encoding="utf-8")
    return result


def to_markdown(result: dict) -> str:
    h = result["headline"]
    lines = [
        "# N05 历史复算基准",
        "",
        "基线：`%s`" % result["baseline_root"],
        "",
        "## 实测记录（HISTORICAL_RECOMPUTE / MEASURED）",
        "",
        "| 指标 | 值 | 标签 |",
        "| --- | --- | --- |",
        "| OS 启动事实（started） | %s | MEASURED |" % h["launches_measured"],
        "| 其中非 test_only 启动 | %s | MEASURED |" % h["launches_productive"],
        "| 模型预留记录 | %s | HISTORICAL_RECOMPUTE |" % h["model_reservations"],
        "| 已上报 Token | %s | REPORTED |" % h["tokens_reported"],
        "| 未上报 Token 的预留行 | %s | UNKNOWN |" % h["tokens_unknown_rows"],
        "| 配额 bucket 行 | %s | HISTORICAL_RECOMPUTE |" % h["bucket_rows"],
        "| 别名 bucket 行 | %s | HISTORICAL_RECOMPUTE |" % h["alias_bucket_rows"],
        "| codex 同一会话双身份 | %s | HISTORICAL_RECOMPUTE |"
        % h["codex_identity_duplicates"],
        "",
        "## 策略重放（SIMULATED，不是实测节省）",
        "",
        "历史模型调用合计 %s，按 N05 形状重放为 %s，差值 %+d。"
        % (h["replay_model_calls_before"], h["replay_model_calls_after"],
           h["replay_model_calls_before"] - h["replay_model_calls_after"]),
        "",
        "历史计划本身已在简单任务上使用 single_worker，因此该重放差值不代表新增节省。",
        "",
        "## 项目记忆按需读取（CHARS_PROXY，非 Token）",
        "",
        "扫描 %s 个 memory.json：完整 %s 字符，按需切片 %s 字符，字符代理减少 %.1f%%。"
        % (h["memory_files"], h["memory_full_chars"], h["memory_slice_chars"],
           (h["memory_ratio_proxy"] or 0.0) * 100),
        "该比例只描述字符体积；未运行 tokenizer，Token 与金额仍为 UNKNOWN。",
        "",
        "## 账单",
        "",
        "金额：**UNKNOWN**（未导入供应商账单）。估算：**UNKNOWN**（无已验证单价）。",
        "",
        "## 结论边界",
        "",
        "- 启动次数、模型预留、Token、账单是四个不同单位，不在此相加。",
        "- 未测量数据不得宣传固定节省百分比；本报告固定节省百分比标记为 `NOT_CLAIMED`。",
    ]
    duplicates = result["sessions"]["codex_identity_duplicates"]
    if duplicates:
        lines.extend(["", "## 双身份证据", ""])
        for item in duplicates:
            lines.append("- `%s` 中 session `%s` 同时登记为 %s"
                         % (item["path"], item["session_id"], ", ".join(item["clients"])))
    return "\n".join(lines) + "\n"
