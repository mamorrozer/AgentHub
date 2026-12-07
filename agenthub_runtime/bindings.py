# -*- coding: utf-8 -*-
"""旧 MCP 绑定 / 旧 PYTHONPATH 的只读扫描。

只读 AgentHub 自身目录链上的 MCP 配置文件（以及显式传入路径），
不读取用户全局客户端配置，不修改任何文件，不启动任何进程。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import version

CONFIG_NAMES = (".mcp.json", "mcp.json", "mcp_config.json")
MAX_ANCESTOR_LEVELS = 4


def candidate_configs(app_root) -> list[Path]:
    roots = [Path(app_root)]
    parent = roots[0]
    for _ in range(MAX_ANCESTOR_LEVELS):
        parent = parent.parent
        if parent == parent.parent:
            break
        roots.append(parent)
    found = []
    for root in roots:
        for name in CONFIG_NAMES:
            path = root / name
            if path.is_file():
                found.append(path)
    for extra in (os.environ.get("AGENTHUB_MCP_CONFIGS") or "").split(os.pathsep):
        extra = extra.strip()
        if extra and Path(extra).is_file():
            found.append(Path(extra))
    # 去重且保持顺序
    seen, unique = set(), []
    for path in found:
        key = str(path.resolve()).lower()
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def nearest_baseline(target) -> dict | None:
    """从 target 向上找到最近的 VERSION.json，判断它属于哪个基线。"""
    path = Path(target)
    if path.is_file():
        path = path.parent
    for _ in range(8):
        candidate = path / version.MANIFEST_NAME
        if candidate.is_file():
            try:
                doc = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {"root": str(path), "version": "UNREADABLE", "build_id": None,
                        "source_digest": None}
            return {
                "root": str(path),
                "version": doc.get("version"),
                "build_id": doc.get("build_id"),
                "channel": doc.get("channel"),
                "source_digest": doc.get("source_digest"),
            }
        if path.parent == path:
            break
        path = path.parent
    return None


def _same_baseline(a: dict | None, b: dict) -> bool:
    if not a:
        return False
    return (a.get("build_id") and a.get("build_id") == b.get("build_id")) or (
        a.get("source_digest") and a.get("source_digest") == b.get("source_digest"))


def _check_pythonpath(value: str, app_root, issues, where) -> None:
    for entry in (value or "").split(os.pathsep):
        entry = entry.strip()
        if not entry:
            continue
        base = Path(entry)
        if not base.exists():
            issues.append({"code": "MCP_STALE_PYTHONPATH", "level": "WARN", "where": where,
                           "detail": "PYTHONPATH 条目不存在：%s" % entry})
            continue
        try:
            base = base.resolve()
        except OSError:
            continue
        if version.is_inside(base, app_root):
            continue
        if any((base / name / "__init__.py").is_file()
               for name in ("personal", "engine", "l01", "agenthub_runtime")) \
                or (base / version.MANIFEST_NAME).is_file():
            issues.append({"code": "MCP_FOREIGN_ROOT", "level": "WARN", "where": where,
                           "detail": "PYTHONPATH 指向其它 AgentHub 根：%s" % base})


def analyse_server(name: str, spec: dict, app_root, current: dict) -> dict:
    issues = []
    command = str(spec.get("command") or "")
    args = [str(a) for a in (spec.get("args") or []) if isinstance(a, (str, int))]
    env = spec.get("env") if isinstance(spec.get("env"), dict) else {}

    interpreter = {"path": command, "exists": bool(command) and Path(command).is_file()}
    if command and not interpreter["exists"]:
        issues.append({"code": "MCP_INTERPRETER_MISSING", "level": "WARN",
                       "detail": "解释器不存在：%s" % command})
    elif command:
        base = nearest_baseline(command)
        if base and not _same_baseline(base, current):
            issues.append({"code": "MCP_FOREIGN_INTERPRETER", "level": "WARN",
                           "detail": "解释器来自其它基线：%s (%s/%s)" % (
                               command, base.get("version"), base.get("build_id"))})

    scripts = []
    for arg in args:
        if arg.lower().endswith((".py", ".pyw", ".mjs", ".js")):
            path = Path(arg)
            exists = path.is_file()
            scripts.append({"path": arg, "exists": exists})
            if not exists:
                issues.append({"code": "MCP_SCRIPT_MISSING", "level": "WARN",
                               "detail": "入口脚本不存在：%s" % arg})
                continue
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if not version.is_inside(resolved, app_root):
                issues.append({"code": "MCP_BINDING_OUTSIDE_APP_ROOT", "level": "WARN",
                               "detail": "入口脚本在程序根之外：%s" % resolved,
                               "baseline": nearest_baseline(resolved)})

    _check_pythonpath(str(env.get("PYTHONPATH") or ""), app_root, issues, name)

    for key in ("TASK45_AGENTHUB_RELEASE_ROOT", "AGENTHUB_APP_ROOT", "AGENTHUB_ROOT"):
        value = str(env.get(key) or "").strip()
        if not value:
            continue
        try:
            base = Path(value).resolve()
        except OSError:
            continue
        if not version.is_inside(base, app_root):
            issues.append({"code": "MCP_ENV_WRONG_ROOT", "level": "WARN",
                           "detail": "%s=%s 与本程序根不一致" % (key, base)})

    if "AGENTHUB_APP_ROOT" not in env and "AGENTHUB_DATA_DIR" not in env:
        issues.append({"code": "MCP_NO_RUNTIME_ENV", "level": "INFO",
                       "detail": "绑定未声明 AGENTHUB_APP_ROOT/AGENTHUB_DATA_DIR，"
                                 "无法从配置本身判断版本；建议用 runtime_switch 生成规范绑定"})

    return {"name": name, "command": command, "interpreter": interpreter,
            "scripts": scripts, "env_keys": sorted(env.keys()), "issues": issues}


def scan(app_root=None) -> dict:
    app_root = Path(app_root or version.APP_ROOT)
    current = version.load_manifest(app_root)
    configs, issues = [], []
    for path in candidate_configs(app_root):
        entry = {"path": str(path), "servers": [], "error": None}
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            entry["error"] = "%s: %s" % (type(exc).__name__, exc)
            issues.append({"code": "MCP_CONFIG_UNREADABLE", "level": "WARN",
                           "detail": "%s (%s)" % (path, entry["error"])})
            configs.append(entry)
            continue
        servers = doc.get("mcpServers") or doc.get("servers") or {}
        if not isinstance(servers, dict):
            servers = {}
        for name, spec in servers.items():
            if not isinstance(spec, dict):
                continue
            result = analyse_server(name, spec, app_root, current)
            entry["servers"].append(result)
            issues.extend(result["issues"])
        configs.append(entry)
    return {
        "schema": "agenthub.runtime.bindings/1",
        "root": str(app_root),
        "configs": configs,
        "issues": issues,
        "scanned": len(configs),
    }


# ------------------------------------------------------------ 环境变量扫描
def env_report(app_root=None) -> dict:
    app_root = Path(app_root or version.APP_ROOT)
    doc = version.load_manifest(app_root)
    issues = []
    pythonpath = (os.environ.get("PYTHONPATH") or "").strip()
    entries = []
    for entry in pythonpath.split(os.pathsep):
        entry = entry.strip()
        if not entry:
            continue
        base = Path(entry)
        info = {"entry": entry, "exists": base.exists(), "inside_app": False,
                "foreign_baseline": None}
        try:
            resolved = base.resolve()
            info["inside_app"] = version.is_inside(resolved, app_root)
            for name in ("personal", "engine", "l01", "agenthub_runtime"):
                if (resolved / name / "__init__.py").is_file():
                    info.setdefault("provides", []).append(name)
            if not info["inside_app"]:
                base_doc = nearest_baseline(resolved)
                if base_doc:
                    info["foreign_baseline"] = base_doc
                    issues.append({
                        "code": "PYTHONPATH_FOREIGN_BASELINE", "level": "WARN",
                        "detail": "PYTHONPATH 条目属于其它基线：%s (%s/%s)" % (
                            resolved, base_doc.get("version"), base_doc.get("build_id")),
                    })
                elif info.get("provides"):
                    issues.append({
                        "code": "PYTHONPATH_SHADOW", "level": "WARN",
                        "detail": "PYTHONPATH 条目可抢先导入 AgentHub 模块：%s" % resolved,
                    })
        except OSError:
            info["exists"] = False
        entries.append(info)

    data_env = (os.environ.get("AGENTHUB_DATA_DIR") or "").strip()
    project_env = (os.environ.get("AGENTHUB_PROJECT") or "").strip()
    if pythonpath:
        issues.append({"code": "PYTHONPATH_SET", "level": "INFO",
                       "detail": "进程显式设置了 PYTHONPATH：%s" % pythonpath})
    if os.environ.get("PYTHONHOME"):
        issues.append({"code": "PYTHONHOME_SET", "level": "WARN",
                       "detail": "PYTHONHOME 被设置（%s），可能改变解释器行为"
                                 % os.environ["PYTHONHOME"]})
    return {"schema": "agenthub.runtime.env/1", "pythonpath": pythonpath,
            "entries": entries, "data_dir": data_env, "project": project_env,
            "pythonhome": os.environ.get("PYTHONHOME"),
            "manifest_version": doc.get("version"),
            "issues": issues}


# --------------------------------------------------------------- 数据根检查
def data_root_report(app_root=None) -> dict:
    app_root = Path(app_root or version.APP_ROOT)
    test_mode = (os.environ.get("AGENTHUB_DATA_ROOT_MODE") or "").strip().lower() == "test"
    raw = (os.environ.get("AGENTHUB_TEST_DATA_ROOT") if test_mode else os.environ.get("AGENTHUB_DATA_DIR")) or ""
    raw = raw.strip()
    issues = []
    if not raw:
        issues.append({"code": "DATA_ROOT_UNSET", "level": "FAIL",
                       "detail": "未声明 AGENTHUB_DATA_DIR；v0.4.x 不再把程序根当数据根"})
        return {"schema": "agenthub.runtime.data/1", "mode": "refused",
                "declared": None, "data_root": "", "app_root": str(app_root),
                "exists": False, "writable": False, "issues": issues}
    data_root = Path(raw).expanduser()
    mode = "test" if test_mode else "external"
    resolved = data_root.resolve() if data_root.exists() else data_root
    writable = bool(data_root.exists() and os.access(data_root, os.W_OK))
    info = {"schema": "agenthub.runtime.data/1", "mode": mode,
            "declared": raw or None, "data_root": str(resolved),
            "app_root": str(app_root), "exists": data_root.exists(),
            "writable": writable, "issues": issues}

    if mode == "external":
        if not data_root.exists():
            issues.append({"code": "DATA_ROOT_MISSING", "level": "WARN",
                           "detail": "AGENTHUB_DATA_DIR 不存在：%s" % resolved})
        if version.is_inside(resolved, app_root):
            issues.append({"code": "DATA_ROOT_INSIDE_APP", "level": "WARN",
                           "detail": "数据根位于程序根内部，升级可能覆盖用户数据：%s" % resolved})
        base_doc = nearest_baseline(resolved)
        if base_doc and not _same_baseline(base_doc, version.load_manifest(app_root)):
            issues.append({"code": "DATA_ROOT_FOREIGN_BASELINE", "level": "FAIL",
                           "detail": "数据根指向其它版本安装目录：%s (%s/%s)" % (
                               resolved, base_doc.get("version"), base_doc.get("build_id"))})

    project_env = (os.environ.get("AGENTHUB_PROJECT") or "").strip()
    if project_env:
        project = Path(project_env).expanduser()
        if not project.exists():
            issues.append({"code": "PROJECT_MISSING", "level": "WARN",
                           "detail": "AGENTHUB_PROJECT 不存在：%s" % project})
        elif mode == "external" and not version.is_inside(project, resolved):
            issues.append({"code": "PROJECT_OUTSIDE_DATA_ROOT", "level": "WARN",
                           "detail": "AGENTHUB_PROJECT 不在数据根内：%s" % project})
    return info
