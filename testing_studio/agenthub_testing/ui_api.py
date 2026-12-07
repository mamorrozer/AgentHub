# -*- coding: utf-8 -*-
"""Read/write API for the testing workbench UI.

This is a single-process job wrapper around the same CLI runner, not a second
scheduler: at most one run is active, no queue, no retry, no multi-agent
dispatch.
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import blackbox, defects, execute, report, spec, util

ROOT = Path(__file__).resolve().parents[1]
_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,120}$")
_JOBS: Dict[str, Dict[str, Any]] = {}
_ACTIVE = {"job_id": None}
_LOCK = threading.Lock()


def _ok(doc: Any) -> Tuple[int, Dict[str, Any]]:
    return 200, doc


def _err(code: str, message: str, status: int = 400) -> Tuple[int, Dict[str, Any]]:
    return status, {"error": message, "code": code}


def run_dir(run_id: str) -> Path:
    if not run_id or not _RUN_ID.match(run_id):
        raise ValueError("非法 run_id")
    target = (util.runs_dir(ROOT) / run_id).resolve()
    try:
        target.relative_to((util.runs_dir(ROOT)).resolve())
    except ValueError as exc:
        raise ValueError("run 路径越界") from exc
    if not target.is_dir():
        raise FileNotFoundError("运行不存在")
    return target


def list_runs(limit: int = 60) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for path in (util.runs_dir(ROOT)).glob("*/summary.json"):
        summary = util.read_json(path)
        if not summary:
            continue
        rows.append({
            "run_id": summary.get("run_id"), "target": summary.get("target"),
            "label": summary.get("label"), "finished_at": summary.get("finished_at"),
            "counts": summary.get("counts"), "tri_state": summary.get("tri_state"),
            "defect_count": summary.get("defect_count", 0),
            "duration_ms": summary.get("duration_ms"),
        })
    rows.sort(key=lambda item: item.get("finished_at") or "", reverse=True)
    return rows[:limit]


def _latest_run_id() -> Optional[str]:
    pointer = util.read_json(util.runs_dir(ROOT) / "latest.json") or {}
    rid = pointer.get("run_id")
    if rid and (util.runs_dir(ROOT) / rid / "summary.json").is_file():
        return rid
    rows = list_runs(1)
    return rows[0]["run_id"] if rows else None


def _protocol_summary() -> Dict[str, Any]:
    doc = spec.load_protocol()
    return {
        "protocol_id": doc.get("protocol_id"), "title": doc.get("title"),
        "requirements": len(doc.get("requirements") or []),
        "messages": len(doc.get("messages") or []),
        "max_payload": (doc.get("frame") or {}).get("max_payload"),
        "disclaimer": doc.get("disclaimer"),
    }


def overview() -> Dict[str, Any]:
    targets = (util.read_json(ROOT / "targets" / "targets.json") or {}).get("targets") or []
    runs = list_runs(200)
    latest_by_target: Dict[str, Dict[str, Any]] = {}
    for row in runs:
        latest_by_target.setdefault(row["target"], row)
    confirmed = 0
    for rid in {row["run_id"] for row in runs}:
        doc = util.read_json(util.runs_dir(ROOT) / rid / "defects.json") or {}
        confirmed += len([d for d in doc.get("defects") or [] if d.get("status") == "CONFIRMED"])
    cases = util.read_cases(ROOT) or {}
    latest_id = _latest_run_id()
    latest = util.read_json(util.runs_dir(ROOT) / latest_id / "summary.json") if latest_id else None
    return {
        "schema": "agenthub.testing.ui-overview/1",
        "version": __import__("agenthub_testing").__version__,
        "protocol": _protocol_summary(),
        "counts": {
            "targets": len(targets), "runs": len(runs), "cases": cases.get("case_count"),
            "confirmed_defects": confirmed,
        },
        "targets": targets,
        "target_matrix": [{
            "target": target["id"], "label": target.get("label"),
            "transports": target.get("transports"),
            "latest": latest_by_target.get(target["id"]),
        } for target in targets],
        "recent_runs": runs[:8],
        "latest": latest,
        "policy": {
            "blackbox": True, "network": "loopback-only", "hardware": False,
            "online_model_calls": False, "single_job": True,
        },
    }


def _with_run(query: Dict[str, str], key: str = "run_id") -> str:
    rid = (query.get(key) or "").strip()
    if not rid:
        rid = _latest_run_id() or ""
    if not rid:
        raise FileNotFoundError("还没有运行记录")
    return rid


def handle_get(path: str, query: Dict[str, str]) -> Tuple[int, Dict[str, Any]]:
    try:
        if path == "/api/testing/overview":
            return _ok(overview())
        if path == "/api/testing/runs":
            return _ok({"runs": list_runs(int(query.get("limit") or 60))})
        if path == "/api/testing/cases":
            doc = util.read_cases(ROOT)
            if not doc:
                return _err("NO_CASES", "尚未生成用例，先运行 design", 404)
            return _ok(doc)
        if path == "/api/testing/run":
            rid = _with_run(query)
            return _ok(util.read_json(run_dir(rid) / "summary.json"))
        if path in ("/api/testing/matrix", "/api/testing/coverage"):
            rid = _with_run(query)
            doc = util.read_json(run_dir(rid) / "coverage.json")
            if not doc:
                return _err("NO_COVERAGE", "该运行尚未生成覆盖矩阵", 404)
            return _ok(doc)
        if path == "/api/testing/defects":
            rid = _with_run(query)
            doc = util.read_json(run_dir(rid) / "defects.json")
            return _ok(doc or {"run_id": rid, "defects": [], "defect_count": 0})
        if path == "/api/testing/evidence":
            rid = _with_run(query)
            doc = util.read_json(run_dir(rid) / "evidence_index.json")
            if not doc:
                doc = report.evidence_index(run_dir(rid), ROOT)
            return _ok(doc)
        if path == "/api/testing/report":
            rid = _with_run(query)
            report_path = run_dir(rid) / "REPORT.md"
            if not report_path.is_file():
                return _err("NO_REPORT", "该运行尚未生成报告", 404)
            return _ok({"run_id": rid, "markdown": report_path.read_text(encoding="utf-8"),
                        "path": util.rel(ROOT, report_path),
                        "sha256": util.sha256_file(report_path)})
        if path == "/api/testing/file":
            rid = _with_run(query)
            rel = (query.get("path") or "").strip().replace("\\", "/")
            if not rel or rel.startswith("/") or ".." in rel.split("/"):
                return _err("BAD_PATH", "非法文件路径", 400)
            target = (run_dir(rid) / rel).resolve()
            try:
                target.relative_to(run_dir(rid))
            except ValueError:
                return _err("BAD_PATH", "路径越界", 400)
            if not target.is_file() or target.stat().st_size > 512 * 1024:
                return _err("NO_FILE", "文件不存在或过大", 404)
            return _ok({"path": rel, "text": target.read_text(encoding="utf-8", errors="replace")})
        if path == "/api/testing/job":
            job_id = (query.get("id") or "").strip()
            job = _JOBS.get(job_id)
            if not job:
                return _err("NO_JOB", "任务不存在", 404)
            return _ok(job)
        if path == "/api/testing/session":
            return _ok({"ok": True, "csrf": "l05-managed"})
        return _err("UNKNOWN_API", "未知 API: %s" % path, 404)
    except FileNotFoundError as exc:
        return _err("NOT_FOUND", str(exc), 404)
    except ValueError as exc:
        return _err("INVALID", str(exc), 400)
    except Exception as exc:  # noqa: BLE001
        return _err("API_FAILED", "%s: %s" % (type(exc).__name__, exc), 500)


def dispatch_get(path: str, query: Dict[str, str]) -> Tuple[int, Dict[str, Any]]:
    """Return the UI envelope used by AgentHub's L05 router.

    The standalone server wraps ``handle_get`` itself; L05 calls this helper so
    both front-ends receive the same ``{"ok", "data", "error"}`` contract.
    """
    status, doc = handle_get(path, query)
    if status >= 400:
        return status, {"ok": False, "data": {}, "error": doc.get("error") or "API 失败",
                        "code": doc.get("code") or "API_FAILED"}
    return status, {"ok": True, "data": doc, "error": None}


def _job_worker(job_id: str, target: str, channels: List[str], label: str, tools: bool) -> None:
    job = _JOBS[job_id]
    started = time.time()
    blackbox.install()
    try:
        job.update({"phase": "running", "message": "执行测试计划"})
        summary = execute.run_suite(target, _cases(), label=label, channels=channels,
                                    tool_checks=tools, root=ROOT)
        job.update({"run_id": summary["run_id"], "counts": summary["counts"],
                    "phase": "analyzing", "message": "提取缺陷与最小复现"})
        out = defects.analyze_run(summary["run_id"], ROOT)
        job.update({"phase": "reporting", "message": "生成报告与证据包"})
        report.generate(summary["run_id"], ROOT)
        report.export_bundle(summary["run_id"], ROOT)
        job.update({"phase": "done", "status": "done",
                    "tri_state": out["summary"]["tri_state"],
                    "defect_count": out["stats"]["total"],
                    "duration_ms": int((time.time() - started) * 1000),
                    "message": "完成"})
    except Exception as exc:  # noqa: BLE001
        job.update({"phase": "failed", "status": "failed",
                    "error": "%s: %s" % (type(exc).__name__, exc),
                    "duration_ms": int((time.time() - started) * 1000)})
    finally:
        blackbox.deactivate()
        _ACTIVE["job_id"] = None


def _cases() -> List[Dict[str, Any]]:
    doc = util.read_cases(ROOT) or {}
    return doc.get("cases") or []


def _start_job(payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    with _LOCK:
        if _ACTIVE["job_id"]:
            return _err("BUSY", "已有测试在运行；本工作台只允许单任务", 409)
        target = str(payload.get("target") or "").strip()
        catalog = {t["id"] for t in (util.read_json(ROOT / "targets" / "targets.json") or {}).get("targets") or []}
        if target not in catalog:
            return _err("BAD_TARGET", "未知合成靶标", 400)
        channels = payload.get("channels") or ["loopback", "tcp", "udp", "serial", "serial_com"]
        channels = [str(c) for c in channels if str(c) in
                    ("loopback", "tcp", "udp", "serial", "serial_com")]
        if not channels:
            return _err("BAD_CHANNELS", "没有可用通道", 400)
        label = re.sub(r"[^A-Za-z0-9_-]", "_", str(payload.get("label") or "ui"))[:32] or "ui"
        job_id = "job_%s_%s" % (util.stamp(), len(_JOBS) + 1)
        job = {"id": job_id, "status": "queued", "phase": "queued", "target": target,
               "channels": channels, "label": label, "started_at": util.now_iso(),
               "run_id": None, "message": "排队中"}
        _JOBS[job_id] = job
        _ACTIVE["job_id"] = job_id
        thread = threading.Thread(target=_job_worker,
                                  args=(job_id, target, channels, label,
                                        bool(payload.get("tools", True))),
                                  daemon=True)
        thread.start()
        return _ok({"job": job})


def handle_post(path: str, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    try:
        if path == "/api/testing/run":
            return _start_job(payload)
        if path == "/api/testing/analyze":
            rid = str(payload.get("run_id") or _latest_run_id() or "")
            out = defects.analyze_run(rid, ROOT, do_repro=True)
            return _ok({"run_id": rid, "stats": out["stats"]})
        if path == "/api/testing/report":
            rid = str(payload.get("run_id") or _latest_run_id() or "")
            out = report.generate(rid, ROOT)
            out["bundle"] = report.export_bundle(rid, ROOT)
            return _ok(out)
        if path == "/api/testing/export":
            rid = str(payload.get("run_id") or _latest_run_id() or "")
            return _ok(report.export_bundle(rid, ROOT))
        if path == "/api/testing/replay":
            rid = str(payload.get("run_id") or "")
            defect_id = str(payload.get("defect_id") or "")
            out = defects.replay(rid, defect_id, ROOT)
            return _ok(out)
        return _err("UNKNOWN_API", "未知 API: %s" % path, 404)
    except FileNotFoundError as exc:
        return _err("NOT_FOUND", str(exc), 404)
    except ValueError as exc:
        return _err("INVALID", str(exc), 400)
    except Exception as exc:  # noqa: BLE001
        return _err("API_FAILED", "%s: %s" % (type(exc).__name__, exc), 500)


def dispatch_post(path: str, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """Return the normalised L05 envelope for POST testing endpoints."""
    status, doc = handle_post(path, payload)
    if status >= 400:
        return status, {"ok": False, "data": {}, "error": doc.get("error") or "API 失败",
                        "code": doc.get("code") or "API_FAILED"}
    return status, {"ok": True, "data": doc, "error": None}
