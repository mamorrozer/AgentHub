# -*- coding: utf-8 -*-
"""One executable checklist instead of five separate commands.

Every check returns a ``fix`` string the user (or the page) can act on.  A
missing optional component is ``WARN`` with an honest label, never ``OK``.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from . import __version__ as _UX_VERSION
from . import clients, cost, identity, lifecycle, paths, remote, vm, workflows

SCHEMA = "agenthub.ux.doctor/1"


def _add(checks, cid, label, level, detail, fix="", group="install"):
    checks.append({"id": cid, "label": label, "status": level, "detail": detail,
                   "fix": fix, "group": group})


def _identity_checks(checks):
    ident = identity.identity()
    if ident["manifest_present"]:
        _add(checks, "identity", "版本事实源", "OK",
             "%s · %s · build %s" % (ident["version"], ident["channel"], ident["build_id"]),
             group="identity")
    else:
        _add(checks, "identity", "版本事实源", "WARN",
             "缺少 VERSION.json（弱身份，版本取自面板常量 %s）" % ident["version"],
             "发行前由集成者运行 scripts/build_version_manifest.py 重建清单", "identity")
    digest = identity.digest_check()
    if digest.get("state") == "MATCH":
        _add(checks, "digest", "源码摘要", "OK", "与构建记录一致", group="identity")
    elif digest.get("state") == "DRIFT":
        _add(checks, "digest", "源码摘要", "WARN",
             "与构建记录不一致（开发副本正常；发行渠道代表文件被改动）",
             "确认这是开发副本；发行安装请重新解压 zip", "identity")
    else:
        _add(checks, "digest", "源码摘要", "WARN", digest.get("detail") or digest.get("state"),
             "安装 agenthub_runtime 后可复核摘要", "identity")


def _interpreter_checks(checks):
    py = paths.venv_python()
    if py:
        _add(checks, "python", "Python 运行环境", "OK",
             "%s · Python %s" % (str(py), sys.version.split()[0]))
    else:
        _add(checks, "python", "Python 运行环境", "FAIL",
             "缺少 .venv（当前进程：%s）" % sys.executable,
             "运行 install.cmd（需要官方 CPython 3.12）")
    for cid, label, target in (
            ("core", "核心 CLI", paths.personal_cli()),
            ("console", "控制台服务", paths.panel_server()),
            ("ctl", "启停脚本", paths.l05_ctl())):
        if target.is_file():
            _add(checks, cid, label, "OK", paths.rel(target))
        else:
            _add(checks, cid, label, "FAIL", "缺少 %s" % paths.rel(target),
                 "重新解压发行包；不要只复制部分目录")


def _data_checks(checks):
    roots = [("数据根（项目/状态）", paths.data_root()),
             ("控制台数据根", paths.l05_data_root())]
    seen = set()
    for label, root in roots:
        key = str(root).lower()
        if key in seen:
            continue
        seen.add(key)
        ok = paths.writable(root)
        _add(checks, "data:" + label, label, "OK" if ok else "FAIL",
             str(root) + ("" if ok else "（不可写）"),
             "" if ok else "换一个有写权限的位置，或设置 AGENTHUB_DATA_DIR / L05_DATA_DIR",
             "data")
    if not paths.projects_root().is_dir():
        _add(checks, "projects", "项目目录", "OK",
             "%s（首次启动会自动创建示例）" % paths.projects_root(), group="data")


def _runtime_checks(checks):
    status = lifecycle.status()
    if status["running"]:
        _add(checks, "panel", "控制台", "OK",
             "%s · pid %s · 自 %s" % (status["url"], status["pid"], status["started_at"] or "-"),
             group="runtime")
    elif status["state"] == "STARTING_OR_STALE":
        _add(checks, "panel", "控制台", "WARN",
             "有进程 pid %s 但端口 %d 无响应" % (status["pid"], status["port"]),
             "运行 agenthub.cmd restart；或 stop 后重新 start", "runtime")
    else:
        _add(checks, "panel", "控制台", "WARN", "当前未运行（端口 %d）" % status["port"],
             "运行 agenthub.cmd start", "runtime")
    if paths.panel_log().is_file():
        size = paths.panel_log().stat().st_size
        _add(checks, "panel-log", "控制台日志", "OK",
             "%s · %.1f KB" % (paths.rel(paths.panel_log()), size / 1024.0), group="runtime")


def _component_checks(checks):
    client_doc = clients.summary()
    total = client_doc.get("installed") or 0
    verified = client_doc.get("execution_verified") or 0
    source = client_doc.get("source")
    _add(checks, "clients", "AI 客户端", "OK" if total else "WARN",
         "来源 %s · 已安装 %s · 执行验证 %s" % (source, total, verified),
         "在“AI 客户端”面板按向导逐项确认；未验证的客户端不会派发在线请求",
         "components")

    cost_doc = cost.summary()
    if cost_doc.get("available"):
        _add(checks, "cost", "低成本模式", "OK",
             "%s · enabled=%s" % (cost_doc.get("mode"), cost_doc.get("enabled")),
             group="components")
    else:
        _add(checks, "cost", "低成本模式", "WARN",
             "未集成 agenthub_cost / config/cost_mode.json（保持原行为）",
             "由集成者合并 N05 后可用；不影响本地任务", "components")

    flow = workflows.summary()
    _add(checks, "workflows", "工程工作流", "OK" if flow.get("available") else "WARN",
         "%s · 模板 %s" % (flow.get("source"), flow.get("count")),
         "" if flow.get("available") else "由集成者合并 N04（四个工作流入口才会真正可用）",
         "components")

    remote_doc = remote.summary()
    if remote_doc.get("available"):
        _add(checks, "remote", "远程草稿", "OK" if not remote_doc.get("pending") else "WARN",
             "待审批 %s 条；审批只在本机命令行" % remote_doc.get("pending"),
             "运行 agenthub-admin.cmd task-approve <task-id>（面板不提供批准入口）",
             "components")
    else:
        _add(checks, "remote", "远程草稿", "OK",
             "未配置远程任务桥（无常驻收件目录）", group="components")

    vm_doc = vm.summary()
    _add(checks, "vm", "真实 VM", "OK" if vm_doc["ready"] else "WARN",
         vm_doc["detail"],
         "" if vm_doc["ready"] else vm_doc["fallback"],
         "components")

    disk = shutil.disk_usage(str(paths.data_root()))
    _add(checks, "disk", "磁盘空间", "OK" if disk.free > 2 * 1024 ** 3 else "WARN",
         "可用 %.1f GB / 共 %.1f GB" % (disk.free / 1024 ** 3, disk.total / 1024 ** 3),
         "" if disk.free > 2 * 1024 ** 3 else "清理 lab 下的历史副本（只删自己的可重建目录）",
         "data")


def _entry_checks(checks):
    agenthub_cmd = (
        paths.APP_ROOT / "agenthub.cmd"
        if (paths.APP_ROOT / "agenthub.cmd").exists()
        else paths.APP_ROOT / "scripts" / "bin" / "agenthub.cmd"
    )
    ux_panel = (
        paths.APP_ROOT / "src" / "agenthub_ux" / "panel_api.py"
        if (paths.APP_ROOT / "src" / "agenthub_ux" / "panel_api.py").exists()
        else paths.APP_ROOT / "agenthub_ux" / "panel_api.py"
    )
    files = [("agenthub.cmd", agenthub_cmd),
             ("start.html", paths.APP_ROOT / "ui" / "start.html"),
             ("start.js", paths.APP_ROOT / "ui" / "start.js"),
             ("agenthub_ux", ux_panel)]
    missing = [name for name, target in files if not target.exists()]
    if missing:
        _add(checks, "entry", "使用入口", "FAIL",
             "缺少 %s" % ", ".join(missing),
             "重新解压发行包；P03 入口需要 agenthub.cmd + ui/start.*")
    else:
        _add(checks, "entry", "使用入口", "OK",
             "agenthub.cmd · /start.html · 四个工作流", group="install")


def _update_check(checks):
    marker = paths.state_dir() / "install_marker.json"
    if marker.is_file():
        try:
            import json
            doc = json.loads(marker.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            doc = {}
        _add(checks, "update", "上次更新", "OK",
             "%s · 保护的用户数据：%s" % (doc.get("at", "-"),
                                     ", ".join(doc.get("protected") or []) or "projects, memory, permissions"),
             group="update")
    else:
        _add(checks, "update", "更新保护", "OK",
             "更新只覆盖程序文件；data/projects、记忆、权限、运行数据保留",
             group="update")


def run() -> dict:
    checks: list[dict] = []
    _add(checks, "ux", "可用性层", "OK", "agenthub_ux %s" % _UX_VERSION, group="ux")
    _identity_checks(checks)
    _interpreter_checks(checks)
    _entry_checks(checks)
    _data_checks(checks)
    _runtime_checks(checks)
    _component_checks(checks)
    _update_check(checks)
    counts = {"OK": 0, "WARN": 0, "FAIL": 0}
    for item in checks:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    status = "FAIL" if counts["FAIL"] else ("WARN" if counts["WARN"] else "OK")
    fixes = [{"label": c["label"], "fix": c["fix"]} for c in checks if c["fix"]]
    return {
        "schema": SCHEMA,
        "generated_at": identity.now(),
        "status": status,
        "counts": counts,
        "checks": checks,
        "next_fixes": fixes,
        "identity": identity.identity(),
        "runtime": lifecycle.status(),
    }


def render_text(doc: dict | None = None) -> str:
    doc = doc or run()
    lines = ["AgentHub doctor (%s)" % doc["generated_at"],
             "版本 %s · build %s · 状态 %s" % (
                 doc["identity"]["version"], doc["identity"]["build_id"], doc["status"]),
             "数据根 %s" % doc["identity"]["data_root"],
             "-" * 74]
    for item in doc["checks"]:
        lines.append("[%-4s] %-16s %s" % (item["status"], item["id"], item["detail"]))
        if item["status"] != "OK" and item["fix"]:
            lines.append("       修复：%s" % item["fix"])
    lines.append("-" * 74)
    lines.append("OK %d · WARN %d · FAIL %d" % (
        doc["counts"]["OK"], doc["counts"]["WARN"], doc["counts"]["FAIL"]))
    if doc["status"] != "OK":
        lines.append("下一步：按上面的“修复”逐条执行；不自动绕过任何授权。")
    return "\n".join(lines)
