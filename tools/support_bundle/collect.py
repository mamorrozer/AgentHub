# -*- coding: utf-8 -*-
"""Collect bounded, non-content facts for a support bundle."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from .redact import redact_text

ERROR_ADVICE = {
    "CLIENT_AUTH_REQUIRED": "在客户端界面完成登录；不要把账号密码贴到命令行。",
    "QUOTA_BLOCKED": "确认套餐额度与重置时间；恢复前改用 Local 或人工交接。",
    "SERVICE_TIMEOUT": "检查网络与服务状态；恢复后只重跑一次最小任务。",
    "SANDBOX_INIT_FAILED": "重启客户端重建沙箱；仍失败则本轮只接受文本结果。",
    "WRITE_TOOL_UNAVAILABLE": "用最小任务复测写工具；不可用则把写文件交 Local。",
    "ESCALATION_REJECTED": "需要沙箱外写入时由人工在界面明确批准一次。",
    "PERMISSION_REQUIRED": "在交互界面批准工具权限，然后只重跑最小任务。",
    "MODEL_ERROR": "核对模型是否在客户端可用列表；修正配置后重跑一次。",
    "ACP_PROTOCOL_INVALID": "保留报文；该 ACP 路径不作为自动派发依据。",
    "INVALID_RESULT": "先对账工作目录与产物，不重放；确认无副作用再决定。",
    "PROCESS_EXIT_NONZERO": "先对账是否部分写入产物，确认 UNKNOWN 后再重试。",
    "TARGET_NOT_FOUND": "确认探针窗口标题与 token；非白名单窗口不会驱动。",
    "TARGET_AMBIGUOUS": "同一 token 只允许一个窗口；关闭多余实例。",
    "FORBIDDEN_TARGET": "比赛/真实应用窗口永不被驱动；请使用无害探针窗口。",
    "LOCK_CONTENDED": "等待其它桌面任务结束，或改用不占用桌面的路径。",
    "SCREENSHOT_FAILED": "确认窗口仍可见；最小化/关闭的窗口无法截图。",
    "CONFIG_INVALID": "按 docs/errors 的字段说明修正配置；缺必要项时保持阻塞。",
    "DEPENDENCY_MISSING": "按依赖清单安装缺失组件，不要手改版本约束。",
    "STORAGE_LOW": "先看 storage_report 的 dry-run 建议，不要直接删历史数据。",
    "UNKNOWN": "保留本节证据，附上复现命令交人工定位。",
}

SENSITIVE_KEY = re.compile(
    r"(?i)(token|key|secret|password|passwd|cookie|auth|credential|session|"
    r"account|email|phone|proxy|private)")

TOOL_SPECS = (
    ("python", [sys.executable, "--version"], True),
    ("pwsh", ["pwsh", "-NoProfile", "-Command", "$PSVersionTable.PSVersion.ToString()"], True),
    ("node", ["node", "--version"], True),
    ("git", ["git", "--version"], True),
    ("codex", ["codex", "--version"], True),
    ("doubao", ["doubao", "--version"], True),
    ("agy", ["agy", "--version"], True),
    ("workbuddy", None, False),
)


def _run(argv, timeout=8):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              errors="replace", timeout=timeout)
    except PermissionError as exc:
        return {"status": "UNKNOWN", "reason": "PERMISSION_DENIED",
                "detail": type(exc).__name__}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": "UNKNOWN", "reason": type(exc).__name__,
                "detail": str(exc)[:120]}
    output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    clean, _ = redact_text(output.splitlines()[-1] if output else "")
    return {"status": "FOUND" if proc.returncode == 0 else "UNKNOWN",
            "exit_code": proc.returncode, "version": clean[:120]}


def _tool_entry(name):
    spec = next((item for item in TOOL_SPECS if item[0] == name), None)
    if spec is None or spec[1] is None:
        return {"tool": name, "available": None, "status": "MANUAL_ONLY",
                "reason": "no non-interactive version command"}
    argv = spec[1] if spec[1][0] == sys.executable else [shutil.which(spec[1][0]) or spec[1][0]] + spec[1][1:]
    if not shutil.which(argv[0]) and argv[0] != sys.executable:
        return {"tool": name, "available": False, "status": "MISSING"}
    found = _run(argv)
    return {"tool": name, "available": found.get("status") == "FOUND", **found}


def tool_inventory():
    return {"schema": "agenthub.support.tools/1", "tools": [_tool_entry(name)
                                                            for name, _, _ in TOOL_SPECS]}


def _field_tree(value, prefix=""):
    """Only key names + JSON types; never values."""
    rows = []
    if isinstance(value, dict):
        for key, item in value.items():
            path = "%s.%s" % (prefix, key) if prefix else str(key)
            entry = {"field": path, "type": type(item).__name__,
                     "sensitive_name": bool(SENSITIVE_KEY.search(str(key)))}
            rows.append(entry)
            if isinstance(item, (dict, list)):
                rows.extend(_field_tree(item, path))
    elif isinstance(value, list):
        for index, item in enumerate(value[:3]):
            rows.extend(_field_tree(item, "%s[%d]" % (prefix, index)))
    return rows


def config_inventory(paths):
    entries = []
    for raw in paths or []:
        path = Path(raw)
        entry = {"file": path.name}
        if not path.exists():
            entry.update(status="MISSING")
        elif path.is_dir():
            entry.update(status="UNREADABLE", reason="IS_DIRECTORY")
        else:
            try:
                text = path.read_text(encoding="utf-8-sig")
            except PermissionError:
                entry.update(status="UNKNOWN", reason="PERMISSION_DENIED")
            except OSError as exc:
                entry.update(status="UNKNOWN", reason=type(exc).__name__)
            else:
                try:
                    document = json.loads(text)
                except ValueError:
                    keys = re.findall(r"(?m)^\s*\[?([A-Za-z0-9_.-]+)\]?\s*[=:]",
                                      text)
                    entry.update(status="PRESENT", format="text",
                                 fields=[{"field": key, "type": "unknown",
                                          "sensitive_name": bool(SENSITIVE_KEY.search(key))}
                                         for key in keys[:40]])
                else:
                    entry.update(status="PRESENT", format="json",
                                 fields=_field_tree(document)[:80])
        entries.append(entry)
    return {"schema": "agenthub.support.config/1",
            "note": "only field names/types are recorded; values are never read into the bundle",
            "files": entries}


def log_excerpts(paths, *, max_lines=200, max_bytes=24000):
    entries = []
    for raw in paths or []:
        path = Path(raw)
        entry = {"file": path.name}
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except PermissionError:
            entry.update(status="UNKNOWN", reason="PERMISSION_DENIED")
        except OSError as exc:
            entry.update(status="UNKNOWN", reason=type(exc).__name__)
        else:
            clean, counts = redact_text("\n".join(text.splitlines()[-max_lines:]))
            entry.update(status="INCLUDED", lines=len(clean.splitlines()),
                         bytes=min(len(clean.encode("utf-8")), max_bytes),
                         redactions=sum(counts.values()), excerpt=clean[:max_bytes])
        entries.append(entry)
    return {"schema": "agenthub.support.logs/1",
            "policy": "explicit files only; last %d lines; redacted" % max_lines,
            "files": entries}


def error_facts(codes):
    return {"schema": "agenthub.support.errors/1",
            "items": [{"code": str(code).upper(),
                       "advice": ERROR_ADVICE.get(str(code).upper(), ERROR_ADVICE["UNKNOWN"])}
                      for code in codes or []]}


def collect(*, app_version=None, config_paths=None, log_paths=None,
            error_codes=None, repro=None):
    facts = {
        "schema": "agenthub.support.system/1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "app_version": app_version or os.environ.get("AGENTHUB_VERSION") or "UNKNOWN",
        "os": platform.platform(),
        "python": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "machine": platform.machine(),
        "processor_count": os.cpu_count(),
        "exclusions": ["prompt bodies", "credentials", "account identifiers",
                       "real session ids", "private paths", "project source"],
        "collection_notes": ["only explicit log files are read",
                             "config values are never recorded"],
    }
    return {
        "system": facts,
        "tools": tool_inventory(),
        "config": config_inventory(config_paths),
        "logs": log_excerpts(log_paths),
        "errors": error_facts(error_codes),
        "repro": [redact_text(item)[0] for item in (repro or [])],
    }
