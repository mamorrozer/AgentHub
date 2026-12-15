# -*- coding: utf-8 -*-
"""runtime doctor：回答“我现在到底在跑哪个版本、代码从哪来、数据写哪去”。

检查项固定为 8 组，不扩张成新的 F05 全量门禁：
  1 identity       产品版本 / 构建号 / 渠道 / 源码摘要
  2 interpreter    解释器路径、版本、是否程序根内 venv
  3 components     Controller / Panel / 网关 / L01–L05 / Engine 实际加载路径
  4 imports        跨版本导入（顶层模块解析是否逃出程序根）
  5 mcp_bindings   旧 MCP 绑定、旧 PYTHONPATH、错误环境根
  6 env            PYTHONPATH / PYTHONHOME / 数据根环境
  7 data_root      数据根与程序根、项目根的关系
  8 selector       ACTIVE_BASELINE 指针与当前进程是否一致
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import bindings, handshake, profile, switch, version

LEVEL_ORDER = {"OK": 0, "INFO": 0, "WARN": 1, "FAIL": 2}

TITLES = {
    "MCP_BINDING_OUTSIDE_APP_ROOT": "MCP 绑定指向程序根之外",
    "MCP_FOREIGN_ROOT": "MCP PYTHONPATH 指向其它基线",
    "MCP_ENV_WRONG_ROOT": "MCP 环境变量根与本程序根不一致",
    "MCP_NO_RUNTIME_ENV": "MCP 绑定未声明版本根",
    "MCP_INTERPRETER_MISSING": "MCP 解释器不存在",
    "MCP_SCRIPT_MISSING": "MCP 入口脚本不存在",
    "MCP_FOREIGN_INTERPRETER": "MCP 解释器来自其它基线",
    "MCP_STALE_PYTHONPATH": "MCP PYTHONPATH 条目失效",
    "MCP_CONFIG_UNREADABLE": "MCP 配置不可读",
    "PYTHONPATH_FOREIGN_BASELINE": "PYTHONPATH 指向其它基线",
    "PYTHONPATH_SHADOW": "PYTHONPATH 可能抢先导入 AgentHub 模块",
    "PYTHONPATH_SET": "显式设置了 PYTHONPATH",
    "PYTHONHOME_SET": "PYTHONHOME 被设置",
    "DATA_ROOT_FOREIGN_BASELINE": "数据根指向其它版本安装目录",
    "DATA_ROOT_INSIDE_APP": "数据根位于程序根内部",
    "DATA_ROOT_MISSING": "数据根不存在",
    "DATA_ROOT_IS_APP_ROOT": "沿用历史布局（数据与程序同根）",
    "PROJECT_MISSING": "AGENTHUB_PROJECT 不存在",
    "PROJECT_OUTSIDE_DATA_ROOT": "项目不在数据根内",
}


def _item(checks, check_id, level, title, detail=""):
    checks.append({"id": check_id, "level": level, "title": title, "detail": detail})


def _components(app_root) -> list[dict]:
    rows = []
    for comp in profile.COMPONENTS:
        path = app_root / comp["path"]
        entry = app_root / comp["entry"] if comp.get("entry") else None
        row = {
            "id": comp["id"],
            "role": comp["role"],
            "kind": comp["kind"],
            "module": comp.get("module"),
            "declared_path": str(path),
            "path_exists": path.is_dir(),
            "entry": str(entry) if entry else None,
            "entry_exists": bool(entry and entry.is_file()),
            "loaded": False,
            "resolved_path": None,
            "resolved_inside": None,
            "version": None,
            "live_version": None,
            "digest": None,
            "digest_ok": None,
            "files": 0,
        }
        if comp.get("module") and comp["kind"] == "python":
            top = comp["module"].split(".")[0]
            loaded = sys.modules.get(top)
            row["loaded"] = loaded is not None
            resolved = version.resolve_module(comp["module"])
            row["resolved_path"] = resolved.get("file")
            row["resolved_inside"] = (
                version.is_inside(resolved["file"], app_root) if resolved.get("file") else None
            )
        record = (version.load_manifest(app_root).get("components") or {}).get(comp["id"]) or {}
        row["version"] = record.get("version")
        source = comp.get("version_source")
        if source:
            row["live_version"] = version.read_constant(source[0], source[1], app_root)
        dig = version.component_digest(app_root, comp["path"])
        row["files"] = dig["files"]
        row["digest"] = dig["sha256"]
        row["digest_ok"] = (dig["sha256"] == record.get("digest")) if record.get("digest") else None
        rows.append(row)
    return rows


def doctor(app_root=None, *, scan_bindings: bool = True, scan_selector: bool = True) -> dict:
    root = Path(app_root or version.APP_ROOT).resolve()
    for extra in (str(root), str(root / "src")):
        if extra not in sys.path:
            sys.path.insert(0, extra)
    manifest = version.load_manifest(root)
    checks: list[dict] = []

    # 1 identity
    dig = version.source_digest(root)
    recorded = manifest.get("source_digest")
    if not manifest.get("manifest_present"):
        _item(checks, "identity.manifest", "FAIL", "缺少 VERSION.json",
              str(manifest.get("_error")))
    else:
        _item(checks, "identity.manifest", "OK", "VERSION.json 已加载",
              str(manifest.get("manifest_path")))
    if recorded:
        level = "OK" if recorded == dig["sha256"] else (
            "FAIL" if str(manifest.get("channel")).lower() == "release" else "WARN")
        _item(checks, "identity.source_digest", level,
              "源码摘要与构建记录一致" if recorded == dig["sha256"] else "源码摘要与构建记录不一致",
              "%s（当前 %d 个文件）" % (dig["sha256"], dig["files"]))
    else:
        _item(checks, "identity.source_digest", "WARN", "VERSION.json 未记录源码摘要", dig["sha256"])

    # 2 interpreter
    py = sys.version_info
    inside = version.is_inside(sys.executable, root)
    venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    level = "OK" if py >= (3, 10) else "FAIL"
    _item(checks, "interpreter.python", level, "解释器版本 %d.%d.%d" % py[:3],
          "%s（venv=%s，位于程序根内=%s）" % (sys.executable, venv, inside))
    if not inside:
        _item(checks, "interpreter.location", "INFO", "解释器不在程序根内",
              "非自带 venv；跨基线共用解释器时需靠 handshake 判定版本")
    req = str(manifest.get("python_tested") or "")
    if req and "%d.%d.%d" % py[:3] != req:
        _item(checks, "interpreter.tested", "WARN", "与构建期 Python 不一致",
              "构建期 %s，当前 %d.%d.%d" % (req, py[0], py[1], py[2]))

    # 3 components
    components = _components(root)
    for row in components:
        if not row["path_exists"]:
            _item(checks, "component.%s" % row["id"], "FAIL", "组件路径缺失", row["declared_path"])
            continue
        if row["resolved_inside"] is False:
            _item(checks, "component.%s" % row["id"], "FAIL", "模块解析到程序根之外",
                  "%s -> %s" % (row["module"], row["resolved_path"]))
            continue
        if row["live_version"] and row["version"] and row["live_version"] != row["version"]:
            _item(checks, "component.%s" % row["id"], "WARN", "组件版本与登记不一致",
                  "%s 声明 %s / 登记 %s" % (row["id"], row["live_version"], row["version"]))
            continue
        if row["digest_ok"] is False:
            _item(checks, "component.%s" % row["id"], "WARN", "组件源码与构建期不一致",
                  "%s（%d 文件）" % (row["id"], row["files"]))
            continue
        _item(checks, "component.%s" % row["id"], "OK", "组件可定位", row["declared_path"])

    # 4 imports
    imports = []
    for name in profile.TOP_LEVEL_IMPORTS:
        resolved = version.resolve_module(name)
        inside_root = version.is_inside(resolved["file"], root) if resolved.get("file") else None
        imports.append({"module": name, **resolved, "inside_app_root": inside_root})
        if resolved.get("resolved") and not inside_root:
            _item(checks, "import.%s" % name, "FAIL", "跨版本导入：%s" % name,
                  "%s（来自 %s）" % (resolved["file"], resolved.get("origin")))
    shadowed = [i for i in imports if i.get("resolved") and not i.get("inside_app_root")]
    if not shadowed:
        _item(checks, "imports.clean", "OK", "顶层模块均解析到当前程序根", "")

    # 5 mcp bindings
    binding_doc = {"configs": [], "issues": [], "scanned": 0}
    if scan_bindings:
        binding_doc = bindings.scan(root)
        for issue in binding_doc["issues"]:
            level = {"WARN": "WARN", "FAIL": "FAIL", "INFO": "INFO"}.get(issue["level"], "WARN")
            if issue["code"] in {"MCP_SCRIPT_MISSING", "MCP_INTERPRETER_MISSING"}:
                level = "WARN"
            _item(checks, "mcp.%s" % issue["code"], level, TITLES.get(issue["code"], issue["code"]),
                  issue.get("detail", ""))
        if binding_doc["scanned"] == 0:
            _item(checks, "mcp.none", "INFO", "未发现 MCP 配置文件", "")

    # 6 env
    env_doc = bindings.env_report(root)
    for issue in env_doc["issues"]:
        _item(checks, "env.%s" % issue["code"], issue["level"],
              TITLES.get(issue["code"], issue["code"]), issue.get("detail", ""))

    # 7 data root
    data_doc = bindings.data_root_report(root)
    for issue in data_doc["issues"]:
        _item(checks, "data.%s" % issue["code"], issue["level"],
              TITLES.get(issue["code"], issue["code"]), issue.get("detail", ""))
    if not data_doc["issues"]:
        _item(checks, "data.root", "OK", "数据根可用", data_doc["data_root"])

    # 8 selector
    selector_doc = switch.status(root) if scan_selector else {"schema": "agenthub.runtime.active/1",
                                                             "present": False}
    if selector_doc.get("present") and selector_doc.get("active") and selector_doc.get("drift"):
        _item(checks, "selector.drift", "WARN", "当前进程与激活指针不一致",
              "active=%s 当前=%s" % (selector_doc["active"].get("app_root"), root))
    elif selector_doc.get("present") and selector_doc.get("active"):
        active = selector_doc["active"]
        if active.get("source_digest") and active["source_digest"] != dig["sha256"]:
            _item(checks, "selector.digest", "WARN", "激活记录摘要与当前源码不符",
                  "登记 %s / 当前 %s；切换后请重新 register"
                  % (active["source_digest"][:23], dig["sha256"][:23]))
        else:
            _item(checks, "selector.active", "OK", "激活基线一致",
                  "%s (%s)" % (active.get("profile"), active.get("app_root")))
    elif selector_doc.get("present"):
        _item(checks, "selector.pending", "INFO", "指针已登记但尚未激活",
              str(selector_doc.get("pointer")))

    worst = max([LEVEL_ORDER.get(c["level"], 1) for c in checks] or [0])
    status = {0: "OK", 1: "WARN", 2: "FAIL"}[worst]
    return {
        "schema": "agenthub.runtime.doctor/1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "app_root": str(root),
        "identity": version.product_identity(),
        "source": dig,
        "interpreter": {
            "executable": sys.executable,
            "version": "%d.%d.%d" % sys.version_info[:3],
            "prefix": sys.prefix,
            "base_prefix": getattr(sys, "base_prefix", sys.prefix),
            "venv": venv,
            "inside_app_root": inside,
            "argv0": sys.argv[0],
        },
        "components": components,
        "imports": imports,
        "bindings": binding_doc,
        "env": env_doc,
        "data_root": data_doc,
        "selector": selector_doc,
        "handshake": handshake.hello(None),
        "checks": checks,
    }


def render_text(doc: dict) -> str:
    lines = []
    snap = doc["identity"]
    lines.append("AgentHub runtime doctor")
    lines.append("=" * 78)
    lines.append("产品版本      : %s  (%s)" % (snap.get("version"), snap.get("channel")))
    lines.append("构建号        : %s" % snap.get("build_id"))
    lines.append("基线          : %s" % snap.get("baseline_id"))
    lines.append("程序根        : %s" % doc["app_root"])
    recorded = (snap.get("source_digest") or "")[:23]
    lines.append("源码摘要      : %s  (记录 %s / 实际 %d 文件)" % (
        doc["source"]["sha256"][:23], recorded or "无", doc["source"]["files"]))
    it = doc["interpreter"]
    lines.append("解释器        : %s" % it["executable"])
    lines.append("Python        : %s   venv=%s  in_app_root=%s" % (
        it["version"], it["venv"], it["inside_app_root"]))
    lines.append("数据根        : %s  (%s)" % (doc["data_root"]["data_root"], doc["data_root"]["mode"]))
    lines.append("")
    lines.append("组件实际加载路径")
    lines.append("-" * 78)
    lines.append("%-11s %-8s %-6s %s" % ("component", "version", "loaded", "path"))
    for row in doc["components"]:
        ver = row["live_version"] or row["version"] or "-"
        loaded = "yes" if row["loaded"] else "no"
        path = row["resolved_path"] or row["declared_path"]
        lines.append("%-11s %-8s %-6s %s" % (row["id"], ver[:8], loaded, path))
    lines.append("")
    lines.append("检查结果")
    lines.append("-" * 78)
    for check in doc["checks"]:
        lines.append("[%-4s] %-34s %s" % (check["level"], check["id"], check["title"]))
        if check["detail"] and check["level"] != "OK":
            lines.append("       %s" % check["detail"])
    lines.append("")
    lines.append("总体状态: %s" % doc["status"])
    return "\n".join(lines)
