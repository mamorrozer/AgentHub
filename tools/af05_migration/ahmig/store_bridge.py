# -*- coding: utf-8 -*-
"""Thin bridge to the product's own ledger writer (``src.n02.store.TaskStore``).

Why this exists
---------------
AF05 used to ALTER ``tasks`` itself (``N041_COLUMNS``) *and* AE04's
``history_migrate`` also rewrote the same table.  Two independent migration
writers on one SQLite file means two transaction owners, two sets of evidence
and no single place to reason about ordering.

The compatibility matrix already names the owner of those columns:
``src.n02.store.TaskStore._migrate``.  This module therefore *delegates* the
pre-N04.1 uplift to the product (in a subprocess, so the product's real import
graph and DDL are exercised), then verifies from the parent:

* exactly the expected columns were added and none was dropped;
* every pre-existing row is byte-identical under the old column set;
* AE04, not this bridge, owns the history tables.

No stub is substituted.  A missing product module is a refusal.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from . import fsutil
from .errors import Refusal

CANDIDATE = "src/n02/store.py"

#: Two known N04.1 families.  Only used when the caller has no product tree at
#: hand (for example the read-only ``assert_single_writer`` guard); real runs
#: always pass the contract read from the installed product.
N041_LEGACY = {
    "execution_started_at", "execution_finished_at", "executor", "execution_mode",
    "execution_attempt_id", "log_path", "result_sha256", "artifact_root",
    "uncertain_at_result",
}
N041_PRODUCT = {
    "draft_schema", "mode", "template", "engineering_id", "input_digest",
    "policy_digest", "task_key", "workflow", "handoff",
}

_BOOT = r"""
import json, os, sys, traceback
payload = json.loads(os.environ["AF05_PAYLOAD"])
sys.path.insert(0, payload["app_root"])
out = {"ok": False}
try:
    from src.n02.store import TaskStore
    store = TaskStore(payload["db_path"])
    try:
        cols = [row[1] for row in store.db.execute("PRAGMA table_info(tasks)")]
        tables = [row[0] for row in store.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        version = store.db.execute("PRAGMA user_version").fetchone()[0]
        history_enabled = bool(getattr(store, "history_enabled", False))
    finally:
        store.close()
    out = {"ok": True, "columns": cols, "tables": tables, "user_version": version,
           "history_enabled": history_enabled,
           "writer": "src.n02.store.TaskStore._migrate"}
except Exception as exc:
    out = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc),
           "trace": traceback.format_exc()[-4000:]}
sys.stdout.write("AF05RESULT" + json.dumps(out, ensure_ascii=False, default=str))
"""


def locate(app_root: str | Path | None) -> Path | None:
    if not app_root:
        return None
    path = Path(app_root) / CANDIDATE
    return path if path.is_file() else None


_CONTRACT_BOOT = r"""
import json, os, sys, traceback
payload = json.loads(os.environ["AF05_PAYLOAD"])
sys.path.insert(0, payload["app_root"])
try:
    from src.n02.store import N041_COLUMNS
    out = {"ok": True, "columns": dict(N041_COLUMNS)}
except Exception as exc:
    out = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
sys.stdout.write("AF05RESULT" + json.dumps(out, ensure_ascii=False, default=str))
"""

_CONTRACT_CACHE: dict = {}


def contract(app_root: str | Path | None) -> dict:
    """The N04.1 column set as declared by the installed product store."""
    if not app_root:
        raise Refusal("E_PRODUCT_MODULE_MISSING",
                      "未提供目标安装树，无法读取产品 N04.1 列契约",
                      {"candidate": CANDIDATE}, stage="apply")
    key = str(Path(app_root).resolve())
    if key in _CONTRACT_CACHE:
        return _CONTRACT_CACHE[key]
    if not locate(app_root):
        raise Refusal("E_PRODUCT_MODULE_MISSING",
                      "目标安装树缺少 src/n02/store.py，无法确定 N04.1 列契约",
                      {"app_root": key, "candidate": CANDIDATE}, stage="apply")
    env = os.environ.copy()
    env["AF05_PAYLOAD"] = json.dumps({"app_root": key}, ensure_ascii=False)
    env["PYTHONPATH"] = key + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run([sys.executable, "-X", "utf8", "-B", "-c", _CONTRACT_BOOT],
                          capture_output=True, text=True, cwd=key, env=env, timeout=120)
    text = proc.stdout or ""
    index = text.rfind("AF05RESULT")
    if index < 0:
        raise Refusal("E_PRODUCT_CONTRACT", "无法从产品读取 N04.1 列契约",
                      {"stderr": (proc.stderr or "")[-2000:]}, stage="apply")
    answer = json.loads(text[index + len("AF05RESULT"):])
    if not answer.get("ok") or not answer.get("columns"):
        raise Refusal("E_PRODUCT_CONTRACT", "产品未声明 N041_COLUMNS 契约",
                      {"error": answer.get("error")}, stage="apply")
    _CONTRACT_CACHE[key] = answer["columns"]
    return answer["columns"]


def _run(app_root: Path, db_path: Path) -> dict:
    env = os.environ.copy()
    env["AF05_PAYLOAD"] = json.dumps({"app_root": str(app_root), "db_path": str(db_path)},
                                     ensure_ascii=False)
    env["PYTHONPATH"] = str(app_root) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run([sys.executable, "-X", "utf8", "-B", "-c", _BOOT],
                          capture_output=True, text=True, cwd=str(app_root),
                          env=env, timeout=300)
    marker = "AF05RESULT"
    text = proc.stdout or ""
    index = text.rfind(marker)
    if index < 0:
        raise Refusal("E_PRODUCT_CONTRACT", "产品账本写入器子进程未返回结果",
                      {"returncode": proc.returncode, "stdout": text[-3000:],
                       "stderr": (proc.stderr or "")[-3000:]}, stage="apply")
    return json.loads(text[index + len(marker):])


def _columns(conn, table: str) -> list:
    return [row[1] for row in conn.execute('PRAGMA table_info("%s")' % table)]


def _rows_digest(conn, table: str, columns: list) -> str:
    existing = _columns(conn, table)
    keep = [c for c in columns if c in existing]
    if not keep:
        return fsutil.digest_json([])
    rows = [dict(zip(keep, row)) for row in conn.execute(
        'SELECT %s FROM "%s" ORDER BY 1' % (", ".join('"%s"' % c for c in keep), table))]
    return fsutil.digest_json(rows)


def apply(db_path: str | Path, *, app_root: str | Path | None,
          expected_columns: dict) -> dict:
    """Let the product add its own columns, then prove nothing else moved."""
    db_path = Path(db_path)
    app_root = Path(app_root) if app_root else None
    if not locate(app_root):
        raise Refusal("E_PRODUCT_MODULE_MISSING",
                      "目标安装树缺少 src/n02/store.py，拒绝由迁移工具自造任务列",
                      {"app_root": str(app_root) if app_root else None,
                       "candidate": CANDIDATE}, stage="apply")
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        before_cols = _columns(conn, "tasks")
        before_digest = _rows_digest(conn, "tasks", before_cols)
    finally:
        conn.close()

    answer = _run(app_root, db_path)
    if not answer.get("ok"):
        raise Refusal("E_PRODUCT_MIGRATION_FAILED", "产品账本写入器执行失败",
                      {"error": answer.get("error"), "trace": answer.get("trace")},
                      stage="apply")

    conn = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        after_cols = _columns(conn, "tasks")
        after_digest = _rows_digest(conn, "tasks", before_cols)
        tables = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        user_version = conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()

    added = [c for c in after_cols if c not in before_cols]
    dropped = [c for c in before_cols if c not in after_cols]
    missing = [c for c in expected_columns if c not in after_cols]
    unexpected = [c for c in added if c not in expected_columns]
    row_values_unchanged = before_digest == after_digest
    if dropped or missing or unexpected or not row_values_unchanged:
        raise Refusal("E_PRODUCT_MIGRATION_INCOMPLETE",
                      "产品写入器未按 N04.1 列集完成升级",
                      {"dropped": dropped, "missing": missing, "unexpected": unexpected,
                       "row_values_unchanged": row_values_unchanged,
                       "added": added}, stage="apply")

    return {
        "status": "MIGRATED",
        "writer": answer.get("writer"),
        "method": "subprocess",
        "delta": {
            "table": "tasks",
            "columns_before": before_cols,
            "columns_after": after_cols,
            "added_columns": added,
            "row_values_unchanged": row_values_unchanged,
            "rows_digest_before": before_digest,
            "rows_digest_after": after_digest,
        },
        "tables": tables,
        "user_version": user_version,
        "history_enabled": answer.get("history_enabled"),
        "single_writer": {
            "n04_columns": "src.n02.store.TaskStore._migrate",
            "history_schema": "src.n02.history_migrate.apply",
            "ahmig_inline_ddl": False,
        },
    }


def assert_single_writer(db_path: str | Path, *, history_module: str = "AE04",
                         n041_columns=None) -> dict:
    """Refuse a ledger that would need two writers at once.

    ``attempts`` present but N04.1 columns missing means a history writer ran
    before the task writer: the ordering is undefined, so refuse instead of
    guessing which one owns the file.
    """
    db_path = Path(db_path)
    probe = set(n041_columns) if n041_columns else set()
    conn = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True, timeout=5.0)
    try:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        cols = set(_columns(conn, "tasks")) if "tasks" in tables else set()
    finally:
        conn.close()
    has_history = "attempts" in tables
    if probe:
        has_n041 = probe <= cols
    else:
        has_n041 = N041_LEGACY <= cols or N041_PRODUCT <= cols
    state = {
        "has_history": has_history,
        "has_n041": has_n041,
        "n041_probe": sorted(probe) or sorted(N041_PRODUCT | N041_LEGACY),
        "history_writer": history_module,
        "task_writer": "src.n02.store.TaskStore._migrate",
        "ordered": not (has_history and not has_n041),
    }
    if not state["ordered"]:
        raise Refusal("E_MIXED_WRITERS",
                      "账本已含执行历史但缺少 N04.1 列：两个迁移写者的顺序不确定",
                      state, stage="apply")
    return state
