# -*- coding: utf-8 -*-
"""v0.3.0 read-only bridges for the eight-page console.

Each helper reads the same facts its CLI reads; none of them starts a worker,
reserves quota, approves a draft or writes the ledger.  Failures are returned as
an explicit ``state``/``detail`` pair instead of a placeholder number.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for extra in (str(ROOT), str(ROOT / "src")):
    if extra not in sys.path:
        sys.path.insert(0, extra)

_CACHE: dict[str, tuple[float, dict]] = {}


def _redact(value) -> str:
    return str(value or "").replace("\\", "/")


def _data_root() -> Path:
    from agenthub_data_root import resolve
    return resolve("panel", app_root_override=ROOT)


def _engineering_root() -> Path:
    env = str(os.environ.get("AGENTHUB_ENGINEERING_ROOT") or "").strip().strip('"')
    return Path(env).resolve() if env else (_data_root() / "engineering")


def runtime_block() -> dict:
    """N01: product identity + this panel's real handshake result."""
    try:
        from agenthub_runtime import handshake, version  # noqa: WPS433
    except Exception as exc:  # noqa: BLE001
        return {"state": "unavailable", "detail": "%s: %s" % (type(exc).__name__, exc)}
    try:
        doc = handshake.hello("l05")
        manifest = version.load_manifest(ROOT)
    except Exception as exc:  # noqa: BLE001
        return {"state": "error", "detail": "%s: %s" % (type(exc).__name__, exc)}
    ident = doc.get("identity") or {}
    return {
        "state": "ok" if doc.get("status") == "OK" else "warn"
                 if doc.get("status") == "WARN" else "refuse",
        "status": doc.get("status"),
        "version": ident.get("version"),
        "build_id": ident.get("build_id"),
        "channel": ident.get("channel"),
        "baseline_id": ident.get("baseline_id"),
        "source_digest": _redact(ident.get("source_digest")),
        "recorded_digest": _redact(manifest.get("source_digest")),
        "python": ident.get("python_version"),
        "app_root": _redact(ident.get("app_root")),
        "data_root": _redact(_data_root()),
        "manifest_present": ident.get("manifest_present"),
        "issues": [{"code": i.get("code"), "level": i.get("level"),
                    "detail": i.get("detail")} for i in doc.get("issues") or []],
        "components": {k: {"version": v.get("version"), "path": v.get("path"),
                           "digest": _redact(v.get("digest"))}
                       for k, v in (manifest.get("components") or {}).items()},
        "handshake_schema": doc.get("schema"),
    }


def clients_block(*, probe: bool = False, ttl: float = 90.0) -> dict:
    """N03: client readiness / gates / project-level MCP policy."""
    key = "clients:%s" % bool(probe)
    cached = _CACHE.get(key)
    if cached and time.time() - cached[0] < ttl:
        return cached[1]
    try:
        from agenthub_n03 import panel_api  # noqa: WPS433
        doc = panel_api.build(probe=probe)
    except Exception as exc:  # noqa: BLE001
        return {"state": "unavailable",
                "detail": "%s: %s" % (type(exc).__name__, exc)}
    doc["state"] = "ok"
    doc["cache_ttl_seconds"] = ttl
    _CACHE[key] = (time.time(), doc)
    return doc


def _n02_config():
    from n02 import config as n02config  # noqa: WPS433
    env = str(os.environ.get("AGENTHUB_N02_CONFIG") or "").strip().strip('"')
    path = Path(env) if env else (_data_root() / "config" / "n02.json")
    cfg = n02config.load(path)
    return n02config, cfg


def tasks_block() -> dict:
    """N02: intake ledger + inbound drafts, read-only."""
    try:
        _mod, cfg = _n02_config()
    except Exception as exc:  # noqa: BLE001
        return {"state": "unconfigured",
                "detail": "%s: %s" % (type(exc).__name__, exc),
                "hint": "agenthub-admin.cmd task-doctor 或运行 start.cmd 完成首次初始化"}
    drafts = sorted(p.name for p in Path(cfg.inbox).glob("*.json")) \
        if Path(cfg.inbox).is_dir() else []
    rows = []
    counts = {}
    if Path(cfg.ledger).is_file():
        try:
            con = sqlite3.connect("file:%s?mode=ro" % Path(cfg.ledger).as_posix(),
                                  uri=True, timeout=2)
            con.row_factory = sqlite3.Row
            for row in con.execute(
                    "SELECT state, COUNT(*) AS n FROM tasks GROUP BY state"):
                counts[str(row["state"])] = int(row["n"])
            for row in con.execute(
                    "SELECT task_id, project_id, state, mode, template, goal, "
                    "updated_at, last_error FROM tasks ORDER BY received_at DESC LIMIT 25"):
                rows.append({k: row[k] for k in row.keys()})
            con.close()
        except sqlite3.Error as exc:
            return {"state": "unreadable", "detail": "ledger: %s" % exc,
                    "drafts": drafts, "ledger": _redact(cfg.ledger)}
    return {
        "state": "ok",
        "root": _redact(cfg.data_root),
        "inbox": _redact(cfg.inbox),
        "outbox": _redact(cfg.outbox),
        "ledger": _redact(cfg.ledger),
        "counts": counts,
        "tasks": rows,
        "drafts": drafts,
        "approval": {"tty_required": True,
                     "channel": "agenthub-admin.cmd task-approve <task_id>",
                     "panel_endpoint": "not exposed (manual console only)"},
        "workflow_templates": cfg.workflow_templates if cfg.workflow_enabled else [],
        "workflow_enabled": bool(cfg.workflow_enabled),
        "projects": sorted(cfg.projects),
        "missing_projects": sorted(cfg.missing_projects),
        "read_only": True,
    }


def workflows_block() -> dict:
    """N04/N04.1: batch drafts and per-task RESULT.json, read-only."""
    root = _engineering_root()
    if not root.is_dir():
        return {"state": "unconfigured", "root": _redact(root),
                "detail": "工程工作流根尚未创建；运行一次 workflow 或 start.cmd 初始化"}
    batches = []
    drafts = root / "drafts"
    if drafts.is_dir():
        for path in sorted(drafts.glob("*.json")):
            try:
                doc = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            tasks = doc.get("tasks") or []
            batches.append({
                "batch_id": doc.get("batch_id") or path.stem,
                "name": doc.get("name"),
                "source": _redact(doc.get("source")),
                "source_digest": _redact(doc.get("source_digest")),
                "created_at": doc.get("created_at"),
                "tasks": [{"task_id": t.get("task_id"),
                           "template": t.get("template"),
                           "identity_key": t.get("identity_key"),
                           "status": t.get("status")} for t in tasks],
                "counts": doc.get("counts") or {},
            })
    task_rows = []
    tasks_root = root / "tasks"
    if tasks_root.is_dir():
        for result in sorted(tasks_root.glob("*/RESULT.json")):
            try:
                doc = json.loads(result.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            task_rows.append({
                "task_id": doc.get("task_id") or result.parent.name,
                "template": doc.get("template"),
                "status": doc.get("status"),
                "level": doc.get("verification_level"),
                "run_id": doc.get("run_id"),
                "modified_files": len(doc.get("modified_files") or []),
                "tests": doc.get("tests"),
                "known_limitations": doc.get("known_limitations") or [],
                "result_path": _redact(result),
            })
    return {"state": "ok", "root": _redact(root), "batches": batches,
            "tasks": task_rows, "batch_count": len(batches),
            "task_count": len(task_rows),
            "rule": "RESULT.json 的哈希在落盘时从磁盘重算；桥不复制调度器",
            "read_only": True}


def cost_mode_block(project: str | None = None) -> dict:
    """N05: policy shape + canonical codex bucket + four-unit separation."""
    try:
        from agenthub_cost import buckets, policy as cost_policy, roles  # noqa: WPS433
    except Exception as exc:  # noqa: BLE001
        return {"state": "unavailable", "detail": "%s: %s" % (type(exc).__name__, exc)}
    target = project or ""
    try:
        policy = cost_policy.load(target or None)
    except Exception as exc:  # noqa: BLE001
        return {"state": "error", "detail": "%s: %s" % (type(exc).__name__, exc)}
    shape = roles.plan_shape({"kind": "small_change", "owned_files": []}, policy)
    return {
        "state": "ok",
        "enabled": bool(cost_policy.is_active(policy)),
        "policy": cost_policy.describe(policy),
        "bucket_map": buckets.mapping(policy),
        "shape_sample": shape,
        "units": ["launch", "provider_request", "token", "bill"],
        "rule": "四类单位分开；缺失即 UNKNOWN，不归零、不宣称固定节省百分比",
        "read_only": True,
    }
