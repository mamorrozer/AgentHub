# -*- coding: utf-8 -*-
"""Remote task drafts: read-only pending-approval visibility.

The Panel may *show* that drafts are waiting and how many; it may not approve,
budget or release them.  Approval stays a local, single-use console action
(N02), which is exactly what the page tells the user.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import identity, paths

SCHEMA = "agenthub.ux.remote/1"
PENDING_STATES = {"RECEIVED", "PENDING_APPROVAL"}
APPROVED_STATES = {"APPROVED", "RUNNING", "EXECUTING"}
FAILED_STATES = {"FAILED", "REJECTED", "EXPIRED"}


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _config() -> tuple[dict, Path] | tuple[None, None]:
    for candidate in paths.n02_config_candidates():
        doc = _read(candidate)
        if isinstance(doc, dict):
            return doc, candidate
    return None, None


def _resolve(base: Path, value: str) -> Path:
    p = Path(str(value))
    return p if p.is_absolute() else (base / p)


def _db(cfg: dict, cfg_path: Path) -> Path | None:
    base = cfg_path.parent.parent
    for key in ("db", "db_path", "ledger", "state_path"):
        value = cfg.get(key)
        if isinstance(value, str) and value.strip():
            return _resolve(base, value)
    for rel in ("var/n02.db", "var/n02.sqlite3", "n02.db"):
        candidate = base / rel
        if candidate.is_file():
            return candidate
    return None


def _inbox(cfg: dict, cfg_path: Path) -> Path | None:
    base = cfg_path.parent.parent
    for key in ("inbox", "inbox_dir", "drafts_dir"):
        value = cfg.get(key)
        if isinstance(value, str) and value.strip():
            return _resolve(base, value)
    for rel in ("inbox/drafts", "inbox"):
        candidate = base / rel
        if candidate.is_dir():
            return candidate
    return None


def _iso(value) -> str:
    return str(value or "")


def _expired(value: str) -> bool:
    if not value:
        return False
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return when < datetime.now(timezone.utc)


def _rows_from_db(db: Path) -> list[dict] | None:
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True, timeout=3)
    except sqlite3.Error:
        return None
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(tasks)")}
        if not cols:
            return None
        wanted = [c for c in ("task_id", "state", "goal", "project_id", "submitted_by",
                              "received_at", "expires_at", "template", "workflow",
                              "approved_at", "last_error", "result_rel_path")
                  if c in cols]
        rows = []
        for row in con.execute("SELECT %s FROM tasks ORDER BY received_at DESC LIMIT 40"
                               % ", ".join(wanted)):
            rows.append({k: _iso(v) for k, v in zip(wanted, row)})
        return rows
    except sqlite3.Error:
        return None
    finally:
        con.close()


def summary() -> dict:
    cfg, cfg_path = _config()
    base = cfg_path.parent.parent if cfg_path else paths.APP_ROOT
    db = _db(cfg, cfg_path) if cfg else None
    inbox = _inbox(cfg, cfg_path) if cfg else None
    doc = {
        "schema": SCHEMA,
        "available": bool(cfg),
        "config": paths.rel(cfg_path) if cfg_path else "",
        "db": paths.rel(db) if db else "",
        "inbox": paths.rel(inbox) if inbox else "",
        "pending": 0,
        "counts": {},
        "items": [],
        "approve_command": "agenthub-admin.cmd task-approve <task-id>",
        "panel_policy": ("面板只做提示：批准、预算与执行都只在本机命令行完成；"
                         "本页没有批准按钮，也不会替你生成授权。"),
        "state": "NO_BRIDGE",
        "note": "",
    }
    if not cfg:
        doc["note"] = "未配置 N02 远程任务桥；不会有远程草稿。"
        return doc
    if not db or not db.is_file():
        drafts = 0
        if inbox and inbox.is_dir():
            drafts = len(list(inbox.glob("*.json")))
        doc["state"] = "DRAFT_ONLY" if drafts else "EMPTY"
        doc["note"] = ("找不到只读账本（%s）；收件目录有 %d 个草稿，但无法判断审批状态。"
                       % (paths.rel(db or base), drafts))
        doc["approve_command"] = _approve_command(cfg_path)
        return doc

    rows = _rows_from_db(db)
    if rows is None:
        doc["state"] = "UNREADABLE"
        doc["note"] = "账本存在但读取失败（被锁或 schema 不符）；请在命令行 task-list 核对。"
        doc["approve_command"] = _approve_command(cfg_path)
        return doc

    counts: dict[str, int] = {}
    for row in rows:
        state = (row.get("state") or "UNKNOWN").upper()
        counts[state] = counts.get(state, 0) + 1
    pending = [r for r in rows
               if (r.get("state") or "").upper() in PENDING_STATES
               and not _expired(r.get("expires_at"))]
    expired = [r for r in rows
               if (r.get("state") or "").upper() in PENDING_STATES
               and _expired(r.get("expires_at"))]
    for row in pending:
        row["expired"] = False
        row["kind"] = "待本机审批"
        row["summary"] = (row.get("goal") or "")[:120]
    for row in expired:
        row["expired"] = True
        row["kind"] = "已过有效期（需重新投稿）"
    items = pending + expired
    doc.update({
        "pending": len(pending),
        "expired": len(expired),
        "counts": counts,
        "items": items,
        "state": "PENDING" if pending else ("IDLE" if rows else "EMPTY"),
        "approve_command": _approve_command(cfg_path),
        "note": ("有 %d 条远程草稿等待本机审批。" % len(pending)) if pending
                else "没有待审批草稿。",
    })
    return doc


def _approve_command(cfg_path: Path) -> str:
    root = cfg_path.parent.parent
    for name in ("agenthub-admin.cmd", "n02-admin.cmd"):
        if (root / name).is_file() or (paths.APP_ROOT / name).is_file():
            return "%s task-approve <task-id>" % name
    return "python -m n02.cli task-approve <task-id>"


def pending_banner() -> dict:
    doc = summary()
    return {"pending": doc.get("pending", 0),
            "state": doc.get("state"),
            "note": doc.get("note"),
            "approve_command": doc.get("approve_command")}
