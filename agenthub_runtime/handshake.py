# -*- coding: utf-8 -*-
"""轻量版本握手：组件启动时确认“我跑的确实是这个基线”。

不复制授权系统、不做签名链：只比对
  1) 组件登记的路径与模块解析结果（防止旧 PYTHONPATH 抢先导入别的版本）；
  2) 组件自身声明版本 vs VERSION.json 登记版本；
  3) 组件源码摘要 vs 构建期摘要；
  4) 整树源码摘要 vs 构建期摘要。

判定分三档：OK / WARN（提示且继续）/ REFUSE（明确拒绝启动）。
REFUSE 只在以下情况出现：组件路径缺失、模块被解析到程序根之外、
发行渠道下摘要不符、或显式 strict 策略。
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone

from . import profile, version

SCHEMA = "agenthub.runtime.handshake/1"
LEVELS = {"OK": 0, "INFO": 0, "WARN": 1, "REFUSE": 2}


class RuntimeRefusal(RuntimeError):
    """版本不兼容且策略要求拒绝启动。"""

    def __init__(self, message: str, document: dict):
        super().__init__(message)
        self.document = document


def policy() -> str:
    return (os.environ.get("AGENTHUB_RUNTIME_POLICY") or "default").strip().lower()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _refuse_channel(doc) -> bool:
    compat = doc.get("compatibility") or {}
    channels = compat.get("refuse_channels") or ["release"]
    return str(doc.get("channel") or "").lower() in {str(c).lower() for c in channels}


def identity(component: str | None = None) -> dict:
    return version.product_identity(component)


def _issue(codes, code, level, detail, **extra):
    item = {"code": code, "level": level, "detail": detail}
    item.update(extra)
    codes.append(item)


def hello(component: str | None) -> dict:
    """返回握手文档；component 为 None 时只报告身份，不做组件检查。"""
    doc = version.load_manifest()
    app_root = version.APP_ROOT
    channel = str(doc.get("channel") or "unknown").lower()
    strict = policy() == "strict"
    strict_channel = _refuse_channel(doc)
    codes: list[dict] = []

    if not doc.get("manifest_present"):
        _issue(codes, "MANIFEST_MISSING", "REFUSE" if (strict or strict_channel) else "WARN",
               "程序根缺少 VERSION.json：%s" % (doc.get("_error") or "unknown"))

    record = None
    expected_path = None
    resolved = None
    live_version = None
    if component:
        record = (doc.get("components") or {}).get(component)
        if not record:
            _issue(codes, "COMPONENT_NOT_REGISTERED", "WARN",
                   "组件 %s 未登记在 VERSION.json" % component)
        else:
            expected_path = app_root / record.get("path", "")
            if not expected_path.exists():
                _issue(codes, "COMPONENT_PATH_MISSING", "REFUSE",
                       "组件路径不存在：%s" % expected_path)
            if record.get("module") and record.get("kind") == "python":
                resolved = version.resolve_module(record["module"])
                if not resolved.get("resolved"):
                    _issue(codes, "MODULE_NOT_IMPORTABLE", "INFO",
                           "模块 %s 不在当前 sys.path 上（未加载不影响握手）" % record["module"])
                elif not version.is_inside(resolved["file"], app_root):
                    _issue(codes, "MODULE_OUTSIDE_APP_ROOT", "REFUSE",
                           "模块解析到程序根之外：%s" % resolved["file"],
                           expected=str(expected_path))
            source = record.get("version_source")
            if source:
                live_version = version.read_constant(source[0], source[1], app_root)
                declared = record.get("version")
                if live_version and declared and live_version != declared:
                    _issue(codes, "COMPONENT_VERSION_DRIFT",
                           "REFUSE" if (strict or strict_channel) else "WARN",
                           "组件声明 %s，登记 %s" % (live_version, declared),
                           live=live_version, declared=declared)
            if record.get("digest"):
                current = version.component_digest(app_root, record["path"])
                if current["sha256"] != record["digest"]:
                    _issue(codes, "COMPONENT_SOURCE_MODIFIED",
                           "REFUSE" if (strict or strict_channel) else "WARN",
                           "组件源码摘要与构建期不一致（%s）" % record["path"],
                           recorded=record["digest"], current=current["sha256"])

    # F-02：缺失/空/格式非法的摘要不能静默跳过。程序根身份不可校验本身就是一个
    # 告警——否则把 VERSION.json 的 source_digest 清空即可让 doctor 永远说 OK。
    digest_problem = version.digest_problem(doc)
    current_tree = version.source_digest(app_root)
    if digest_problem and doc.get("manifest_present"):
        _issue(codes, "SOURCE_DIGEST_INVALID",
               "REFUSE" if (strict or strict_channel) else "WARN",
               "程序根身份不可校验：%s" % digest_problem,
               current=current_tree["sha256"], files=current_tree["files"])
    elif not digest_problem and current_tree["sha256"] != doc["source_digest"]:
        _issue(codes, "SOURCE_MODIFIED",
               "REFUSE" if (strict or strict_channel) else "WARN",
               "程序根源码摘要与构建期不一致；开发中属正常，发行版代表文件被改动",
               recorded=doc["source_digest"], current=current_tree["sha256"],
               files=current_tree["files"])

    foreign = _foreign_pythonpath(app_root)
    if foreign:
        _issue(codes, "PYTHONPATH_FOREIGN_ROOT",
               "REFUSE" if strict_channel else "WARN",
               "PYTHONPATH 含其它 AgentHub 根：%s" % "; ".join(foreign))

    worst = max([LEVELS.get(i["level"], 1) for i in codes] or [0])
    status = {0: "OK", 1: "WARN", 2: "REFUSE"}[worst]
    if status == "REFUSE" and policy() == "lax" and channel != "release":
        blocking = [c for c in codes if c["level"] == "REFUSE"
                    and c["code"] in {"MODULE_OUTSIDE_APP_ROOT", "COMPONENT_PATH_MISSING"}]
        if not blocking:
            status = "WARN"
            for c in codes:
                if c["level"] == "REFUSE":
                    c["level"] = "WARN"
                    c["downgraded_by"] = "AGENTHUB_RUNTIME_POLICY=lax"

    return {
        "schema": SCHEMA,
        "component": component,
        "status": status,
        "compatible": status != "REFUSE",
        "checked_at": _now(),
        "policy": policy(),
        "identity": identity(component),
        "component_record": record,
        "expected_path": str(expected_path) if expected_path else None,
        "resolved_module": resolved,
        "live_version": live_version,
        "issues": codes,
    }


def _foreign_pythonpath(app_root) -> list[str]:
    foreign = []
    for entry in (os.environ.get("PYTHONPATH") or "").split(os.pathsep):
        entry = entry.strip()
        if not entry:
            continue
        try:
            from pathlib import Path

            base = Path(entry).resolve()
        except OSError:
            continue
        if version.is_inside(base, app_root):
            continue
        # 只关心会“抢注”AgentHub 模块的根，不把普通依赖目录算进来。
        if any((base / name / "__init__.py").is_file() for name in profile.TOP_LEVEL_IMPORTS) \
                or (base / version.MANIFEST_NAME).is_file():
            foreign.append(str(base))
    return foreign


def require(component: str) -> dict:
    """启动期调用；REFUSE 抛出 RuntimeRefusal，附带完整握手文档。"""
    doc = hello(component)
    if not doc["compatible"]:
        message = "AgentHub 版本不兼容，%s 拒绝启动：%s" % (
            component,
            "; ".join("%s(%s)" % (i["code"], i["detail"]) for i in doc["issues"]
                      if i["level"] == "REFUSE"),
        )
        announce(doc)
        raise RuntimeRefusal(message, doc)
    announce(doc)
    return doc


def announce(doc: dict) -> None:
    if (os.environ.get("AGENTHUB_RUNTIME_QUIET") or "").strip() in {"1", "true", "yes"}:
        return
    ident = doc.get("identity") or {}
    line = "[AgentHub runtime] component=%s status=%s version=%s build=%s root=%s python=%s" % (
        doc.get("component"), doc.get("status"), ident.get("version"),
        ident.get("build_id"), ident.get("app_root"), ident.get("python"),
    )
    try:
        sys.stderr.write(line + "\n")
        sys.stderr.flush()
    except Exception:  # pragma: no cover - 输出失败不应影响主流程
        pass


def verify_peer(peer: dict) -> dict:
    """跨进程握手：Controller / Panel / 网关互换 identity 文档后调用。"""
    mine = identity()
    issues = []
    if not isinstance(peer, dict) or not peer.get("build_id"):
        issues.append({"code": "PEER_UNVERIFIED", "level": "WARN" if policy() != "strict" else "REFUSE",
                       "detail": "对端未提供版本事实"})
        return {"schema": SCHEMA, "status": "WARN", "compatible": True,
                "peer": peer, "mine": mine, "issues": issues}
    same_build = peer.get("build_id") == mine.get("build_id")
    same_version = peer.get("version") == mine.get("version")
    if same_build and same_version:
        status = "OK"
        issues.append({"code": "PEER_OK", "level": "OK",
                       "detail": "同一构建 %s" % mine.get("build_id")})
    elif same_version and str(mine.get("channel")).lower() != "release":
        status = "WARN"
        issues.append({"code": "PEER_BUILD_DIFF", "level": "WARN",
                       "detail": "同版本不同构建：%s vs %s" % (mine.get("build_id"), peer.get("build_id"))})
    else:
        status = "REFUSE"
        issues.append({"code": "PEER_INCOMPATIBLE", "level": "REFUSE",
                       "detail": "对端 %s/%s 与本进程 %s/%s 不兼容" % (
                           peer.get("version"), peer.get("build_id"),
                           mine.get("version"), mine.get("build_id"))})
    return {"schema": SCHEMA, "status": status, "compatible": status != "REFUSE",
            "peer": peer, "mine": mine, "issues": issues}
