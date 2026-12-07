# -*- coding: utf-8 -*-
"""Thin bridge to AE04's ``src.n02.history_migrate``.

AF05 must not re-implement the execution-history schema: AE04 owns it, including
its VACUUM-into backup and digest proof.  The bridge therefore *requires* the
module, checks its contract, runs it in a subprocess (so the product's own
import graph is exercised exactly as the product would), and refuses to migrate
when the module is absent or its report lacks evidence.

A stub is never substituted here.  ``E_AE04_MODULE_MISSING`` is a refusal, not a
degraded path.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from . import fsutil
from .errors import Refusal

CANDIDATES = [
    "src/n02/history_migrate.py",
    "src/n02/history.py",
]

_BOOT = r"""
import json, os, sys, traceback
payload = json.loads(os.environ["AF05_PAYLOAD"])
sys.path.insert(0, payload["app_root"])
out = {"ok": False}
try:
    from src.n02 import history_migrate as m
    if payload["action"] == "probe":
        out = {
            "ok": True,
            "names": sorted(n for n in dir(m) if not n.startswith("_")),
            "has_apply": callable(getattr(m, "apply", None)),
            "has_inspect": callable(getattr(m, "inspect", None)),
            "has_rollback": callable(getattr(m, "rollback", None)),
            "schema_version": getattr(m, "HISTORY_SCHEMA_VERSION",
                              getattr(m, "SCHEMA_VERSION", None)),
        }
    else:
        kwargs = {}
        if payload.get("backup_dir"):
            kwargs["backup_dir"] = payload["backup_dir"]
        try:
            result = m.apply(payload["db_path"], **kwargs)
        except TypeError:
            result = m.apply(payload["db_path"], payload.get("backup_dir"))
        out = {"ok": True, "result": result}
except Exception as exc:
    out = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc),
           "trace": traceback.format_exc()[-4000:]}
sys.stdout.write("AF05RESULT" + json.dumps(out, ensure_ascii=False, default=str))
"""


def locate(app_root: str | Path | None, explicit: str | Path | None = None) -> Path | None:
    if explicit:
        path = Path(explicit)
        return path if path.is_file() else None
    if not app_root:
        return None
    for rel in CANDIDATES:
        path = Path(app_root) / rel
        if path.is_file():
            return path
    return None


def _run(app_root: Path, payload: dict) -> dict:
    env = os.environ.copy()
    env["AF05_PAYLOAD"] = json.dumps(payload, ensure_ascii=False)
    env["PYTHONPATH"] = str(app_root) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run([sys.executable, "-c", _BOOT], capture_output=True,
                          text=True, cwd=str(app_root), env=env, timeout=300)
    marker = "AF05RESULT"
    text = proc.stdout or ""
    index = text.rfind(marker)
    if index < 0:
        raise Refusal("E_AE04_CONTRACT", "AE04 子进程未返回结果",
                      {"returncode": proc.returncode, "stdout": text[-3000:],
                       "stderr": (proc.stderr or "")[-3000:]}, stage="ae04")
    return json.loads(text[index + len(marker):])


def probe(app_root: str | Path | None, *, explicit_module: str | Path | None = None) -> dict:
    app_root = Path(app_root) if app_root else None
    module = locate(app_root, explicit_module)
    if not module:
        raise Refusal("E_AE04_MODULE_MISSING",
                      "目标安装树缺少 AE04 的 history_migrate，拒绝自造执行历史",
                      {"app_root": str(app_root) if app_root else None,
                       "candidates": CANDIDATES}, stage="ae04")
    if not app_root:
        app_root = Path(str(module)).parents[2]
    answer = _run(app_root, {"action": "probe", "app_root": str(app_root)})
    if not answer.get("ok"):
        raise Refusal("E_AE04_CONTRACT", "AE04 模块无法导入",
                      answer, stage="ae04")
    if not (answer.get("has_apply") and answer.get("has_inspect")):
        raise Refusal("E_AE04_CONTRACT", "AE04 模块缺少 apply/inspect",
                      answer, stage="ae04")
    return {"module": str(module), "app_root": str(app_root), "probe": answer}


def apply(db_path: str | Path, *, app_root: str | Path | None,
          backup_dir: str | Path | None, explicit_module: str | Path | None = None) -> dict:
    info = probe(app_root, explicit_module=explicit_module)
    app_root = Path(info["app_root"])
    answer = _run(app_root, {"action": "apply", "app_root": str(app_root),
                             "db_path": str(db_path),
                             "backup_dir": str(backup_dir) if backup_dir else None})
    if not answer.get("ok"):
        raise Refusal("E_AE04_FAILED", "AE04 账本迁移执行失败",
                      {"error": answer.get("error"), "trace": answer.get("trace"),
                       "db_path": str(db_path)}, stage="ae04")
    report = answer.get("result")
    if not isinstance(report, dict):
        raise Refusal("E_AE04_CONTRACT", "AE04 apply 未返回结构化报告",
                      {"result": report}, stage="ae04")
    problems = []
    if report.get("ok") is False or str(report.get("status", "")).upper() in ("FAILED", "ERROR"):
        problems.append("report_not_ok")
    if not isinstance(report.get("checks"), dict):
        problems.append("checks_missing")
    backup_report = report.get("backup")
    if not isinstance(backup_report, dict) or not backup_report.get("sha256"):
        problems.append("backup_digest_missing")
    if problems:
        raise Refusal("E_AE04_CONTRACT", "AE04 报告缺少证据字段",
                      {"problems": problems, "report_keys": sorted(report)}, stage="ae04")
    return {"ok": True, "module": info["module"], "app_root": info["app_root"],
            "method": "subprocess", "probe": info["probe"], "report": report,
            "report_sha256": fsutil.digest_json(report),
            "schema_version": info["probe"].get("schema_version")}
