# -*- coding: utf-8 -*-
"""开发版 / 发行版安全切换。

只做三件事：
  1. 在“选择器目录”（默认是程序根的上一级 ``runtime``）登记每个基线；
  2. 用一个原子写入的 ``ACTIVE_BASELINE.json`` 指针表达当前激活项；
  3. 生成规范启动器与 MCP 绑定片段，避免客户端手工写死旧路径。

硬边界：
* 切换只写选择器目录，不写任何安装目录、不改用户项目/记忆/历史/授权；
* 激活前校验目标仍存在且源码摘要未漂移，漂移需 ``--allow-drift`` 才继续；
* 所有写入先写临时文件再 ``os.replace``，失败不会留下半个指针。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import version

POINTER_NAME = "ACTIVE_BASELINE.json"
SCHEMA = "agenthub.runtime.active/1"
PROFILES = ("dev", "release")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def selector_dir(app_root=None) -> Path:
    env = (os.environ.get("AGENTHUB_RUNTIME_SELECTOR") or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (Path(app_root or version.APP_ROOT).resolve().parent / "runtime")


def pointer_path(app_root=None) -> Path:
    return selector_dir(app_root) / POINTER_NAME


def _atomic_write_json(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


def _load_pointer(app_root=None) -> dict:
    path = pointer_path(app_root)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            raise ValueError("pointer 顶层必须是对象")
        doc.setdefault("schema", SCHEMA)
        doc.setdefault("baselines", {})
        doc.setdefault("history", [])
        doc["_path"] = str(path)
        doc["_present"] = True
        return doc
    except FileNotFoundError:
        return {"schema": SCHEMA, "baselines": {}, "history": [], "_path": str(path),
                "_present": False}
    except (OSError, ValueError) as exc:
        return {"schema": SCHEMA, "baselines": {}, "history": [], "_path": str(path),
                "_present": False, "_error": "%s: %s" % (type(exc).__name__, exc)}


def describe(app_root, data_root=None, interpreter=None, profile=None, allow_weak=False) -> dict:
    root = Path(app_root).resolve()
    manifest = version.load_manifest(root)
    weak = not manifest.get("manifest_present")
    if weak and not allow_weak:
        raise ValueError("目标缺少 VERSION.json（弱身份，只能靠 Panel 常量推断）：%s\n"
                         "如确认要登记，加 --allow-weak-identity" % root)
    default_python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    python = Path(interpreter).resolve() if interpreter else (
        default_python if default_python.is_file() else Path(sys.executable))
    dig = version.source_digest(root)
    weak_version = version.read_constant("personal/panel/server.py", "APP_VERSION", root)
    problem = version.digest_problem(manifest)
    return {
        "profile": profile,
        "app_root": str(root),
        "data_root": str(Path(data_root).expanduser().resolve()) if data_root else None,
        "interpreter": str(python),
        "version": manifest.get("version") if not weak else weak_version,
        "channel": manifest.get("channel") if not weak else "weak",
        "build_id": manifest.get("build_id") if not weak else "WEAK-" + dig["sha256"][7:19],
        "baseline_id": manifest.get("baseline_id") if not weak else None,
        "identity_strength": "weak" if weak else "strong",
        "source_digest": dig["sha256"],
        "recorded_digest": manifest.get("source_digest"),
        # F-02：身份不可校验（缺失/空/格式非法）同样算 drift。
        # 「没有记录值」不是「没有漂移」，否则清空该字段即可永久关闭检测。
        "identity_problem": problem,
        "drift": problem is not None or manifest.get("source_digest") != dig["sha256"],
        "registered_at": _now(),
    }


def register(profile, app_root, data_root=None, interpreter=None, allow_weak=False) -> dict:
    if profile not in PROFILES:
        raise ValueError("profile 必须是 %s" % "/".join(PROFILES))
    root = Path(app_root).resolve()
    selector = selector_dir(root)
    default_data = selector / "data" / profile
    record = describe(root, data_root or default_data, interpreter, profile,
                      allow_weak=allow_weak)
    # F-02：强身份但摘要不可校验时拒绝登记，不把一个无法验证的基线写进指针。
    if record.get("identity_problem") and record.get("identity_strength") == "strong":
        raise ValueError("VERSION.json 身份无效（%s）：拒绝登记一个无法校验的基线"
                         % record["identity_problem"])
    doc = _load_pointer(root)
    doc["baselines"][profile] = record
    doc.setdefault("history", []).append({"at": record["registered_at"], "action": "register",
                                          "profile": profile, "app_root": record["app_root"],
                                          "build_id": record["build_id"]})
    doc["history"] = doc["history"][-50:]
    _atomic_write_json(pointer_path(root), {k: v for k, v in doc.items() if not k.startswith("_")})
    _write_launchers(selector, record)
    return record


def activate(profile, app_root, *, allow_drift=False, activate_previous=False) -> dict:
    root = Path(app_root).resolve()
    selector = selector_dir(root)
    doc = _load_pointer(root)
    if activate_previous:
        previous = doc.get("previous_profile")
        if not previous:
            raise ValueError("没有可回退的上一基线")
        profile = previous
    record = (doc.get("baselines") or {}).get(profile)
    if not record:
        raise ValueError("基线 %s 未登记，先执行 register" % profile)
    target = Path(record["app_root"])
    if not target.is_dir():
        raise ValueError("目标程序根不存在：%s" % target)
    current = describe(target, record.get("data_root"), record.get("interpreter"), profile,
                       allow_weak=True)
    if current["drift"] and not allow_drift:
        problem = current.get("identity_problem")
        if problem:
            raise ValueError("基线 %s 身份不可校验（%s）；修复 VERSION.json 后重新 register，"
                             "确认要绕过可加 --allow-drift" % (profile, problem))
        raise ValueError("基线 %s 源码已漂移（记录 %s / 实际 %s）；确认后加 --allow-drift"
                         % (profile, current["recorded_digest"][:23], current["source_digest"][:23]))
    if current["drift"]:
        record.update({"source_digest": current["source_digest"], "drift_accepted_at": _now()})
    previous_profile = (doc.get("active") or {}).get("profile")
    doc["active"] = record
    doc["active_profile"] = profile
    doc["previous_profile"] = previous_profile if previous_profile and previous_profile != profile else doc.get("previous_profile")
    doc["activated_at"] = _now()
    doc.setdefault("history", []).append({"at": doc["activated_at"], "action": "activate",
                                          "profile": profile, "build_id": record.get("build_id"),
                                          "drift": current["drift"]})
    doc["history"] = doc["history"][-50:]
    _atomic_write_json(pointer_path(root), {k: v for k, v in doc.items() if not k.startswith("_")})
    _write_launchers(selector, record)
    return {"active_profile": profile, "active": record, "drift": current["drift"],
            "pointer": str(pointer_path(root))}


def status(app_root=None) -> dict:
    root = Path(app_root or version.APP_ROOT).resolve()
    doc = _load_pointer(root)
    active = doc.get("active")
    result = {"schema": SCHEMA, "present": bool(doc.get("_present")),
              "pointer": str(pointer_path(root)), "active_profile": doc.get("active_profile"),
              "previous_profile": doc.get("previous_profile"), "active": active,
              "baselines": doc.get("baselines"), "history": doc.get("history", [])[-10:],
              "drift": False, "issues": []}
    if doc.get("_error"):
        result["issues"].append({"code": "POINTER_UNREADABLE", "level": "WARN",
                                 "detail": doc["_error"]})
    if active:
        if active.get("app_root") and Path(active["app_root"]).resolve() != root:
            result["drift"] = True
            result["issues"].append({"code": "ACTIVE_APP_ROOT_DIFF", "level": "WARN",
                                     "detail": "激活的是 %s，当前进程是 %s"
                                               % (active["app_root"], root)})
        if active.get("data_root") and not Path(active["data_root"]).exists():
            result["issues"].append({"code": "ACTIVE_DATA_ROOT_MISSING", "level": "WARN",
                                     "detail": str(active["data_root"])})
    return result


# ------------------------------------------------------------- 启动器生成
_PANEL_LAUNCHER = """@echo off
setlocal
set "AGENTHUB_APP_ROOT={app}"
set "AGENTHUB_DATA_DIR={data}"
set "AGENTHUB_RUNTIME_PROFILE={profile}"
set "PYTHONPATH={app}"
set "PYTHONHOME="
"{python}" -B -X utf8 "{app}\\personal\\panel\\server.py" %*
"""

_DOCTOR_LAUNCHER = """@echo off
setlocal
set "AGENTHUB_APP_ROOT={app}"
set "AGENTHUB_DATA_DIR={data}"
set "AGENTHUB_RUNTIME_PROFILE={profile}"
set "PYTHONPATH={app}"
set "PYTHONHOME="
"{python}" -B -X utf8 -m agenthub_runtime doctor --text %*
"""

_CONTROLLER_MCP = """@echo off
setlocal
set "AGENTHUB_APP_ROOT={app}"
set "AGENTHUB_DATA_DIR={data}"
set "AGENTHUB_RUNTIME_PROFILE={profile}"
set "PYTHONPATH={app}"
set "PYTHONHOME="
"{python}" -B -X utf8 -u "{app}\\src\\personal\\controller\\mcp_server.py" %*
"""


def _write_launchers(selector: Path, record: dict) -> None:
    selector.mkdir(parents=True, exist_ok=True)
    profile = record.get("profile") or "dev"
    values = {"app": record["app_root"], "data": record.get("data_root") or record["app_root"],
              "python": record.get("interpreter") or sys.executable, "profile": profile}
    # 只生成当前 profile 的启动器，避免旧版本的启动器残留被误用。
    (selector / ("agenthub-%s-panel.cmd" % profile)).write_text(
        _PANEL_LAUNCHER.format(**values), encoding="utf-8")
    (selector / ("agenthub-%s-doctor.cmd" % profile)).write_text(
        _DOCTOR_LAUNCHER.format(**values), encoding="utf-8")
    (selector / ("agenthub-%s-mcp.cmd" % profile)).write_text(
        _CONTROLLER_MCP.format(**values), encoding="utf-8")
    binding = {
        "mcpServers": {
            "agenthub-controller": {
                "command": values["python"],
                "args": ["-B", "-X", "utf8", "-u", str(Path(values["app"]) / "src" / "personal" / "controller" / "mcp_server.py")],
                "env": {
                    "AGENTHUB_APP_ROOT": values["app"],
                    "AGENTHUB_DATA_DIR": values["data"],
                    "AGENTHUB_RUNTIME_PROFILE": profile,
                    "PYTHONPATH": values["app"],
                    "PYTHONUNBUFFERED": "1",
                },
            }
        }
    }
    _atomic_write_json(selector / ("mcp.%s.json" % profile), binding)
