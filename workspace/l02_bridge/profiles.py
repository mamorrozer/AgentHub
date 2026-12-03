"""配置、scope 矩阵与工具→端点映射。

scope 只用 K04 已声明的 9 个，不新增、不扩权：
screen.read / input.click / input.key / input.type / proc.info /
file.put / file.get / exec.app / agent.lifecycle
"""
from __future__ import annotations

import json
import os
from typing import Any

from .paths import DEFAULT_CONFIG, DEFAULT_CU_POLICY, L02_ROOT

# 12 个 CU 工具 → K04 scope。任何一个工具都必须能追到唯一 scope。
TOOL_SCOPE = {
    "screenshot": "screen.read",
    "list_windows": "proc.info",
    "get_window": "proc.info",
    "read_ui_tree": "proc.info",
    "wait_for": "proc.info",
    "click": "input.click",
    "double_click": "input.click",
    "scroll": "input.click",
    "press_key": "input.key",
    "type_text": "input.type",
    "launch_allowed_app": "exec.app",
    "stop_execution": "agent.lifecycle",
}

# 工具 → Guest 端点（method, path）。screenshot 是 K04 原生端点，其余
# 优先使用 K04 原生输入端点，K04 未覆盖的工具走 L02 扩展端点。
TOOL_ENDPOINT = {
    "screenshot": ("GET", "/v1/screenshot"),
    "list_windows": ("POST", "/v1/tool/list_windows"),
    "get_window": ("POST", "/v1/tool/get_window"),
    "read_ui_tree": ("POST", "/v1/tool/read_ui_tree"),
    "wait_for": ("POST", "/v1/tool/wait_for"),
    "click": ("POST", "/v1/input/click"),
    "double_click": ("POST", "/v1/tool/double_click"),
    "scroll": ("POST", "/v1/tool/scroll"),
    "press_key": ("POST", "/v1/input/key"),
    "type_text": ("POST", "/v1/tool/type_text"),
    "launch_allowed_app": ("POST", "/v1/tool/launch_allowed_app"),
    "stop_execution": ("POST", "/v1/tool/stop_execution"),
}

# K04 原生就有的端点（用于证明协议兼容，不作为 L02 扩展）
K04_NATIVE_ENDPOINTS = (
    ("GET", "/v1/hello"), ("GET", "/v1/status"), ("GET", "/v1/screenshot"),
    ("POST", "/v1/input/click"), ("POST", "/v1/input/key"), ("POST", "/v1/input/type"),
    ("POST", "/v1/file/put"), ("POST", "/v1/file/get"),
    ("POST", "/v1/pause"), ("POST", "/v1/resume"), ("POST", "/v1/stop"),
)

L02_EXTENSION_ENDPOINTS = (
    ("POST", "/v1/tool/list_windows"),
    ("POST", "/v1/tool/get_window"),
    ("POST", "/v1/tool/read_ui_tree"),
    ("POST", "/v1/tool/wait_for"),
    ("POST", "/v1/tool/double_click"),
    ("POST", "/v1/tool/scroll"),
    ("POST", "/v1/tool/type_text"),
    ("POST", "/v1/tool/launch_allowed_app"),
    ("POST", "/v1/tool/stop_execution"),
)


def load_config(path: str | None = None) -> dict:
    with open(path or DEFAULT_CONFIG, "r", encoding="utf-8") as handle:
        document = json.load(handle)
    if document.get("schema") != "l02.config/1":
        raise ValueError("unexpected L02 config schema: %r" % document.get("schema"))
    return document


def load_cu_policy(path: str | None = None) -> dict:
    with open(path or DEFAULT_CU_POLICY, "r", encoding="utf-8") as handle:
        return json.load(handle)


def load_m02(path: str | None = None) -> dict:
    """M02 模式表；缺失时退回只支持 synthetic 的空表，保持 L02 向后兼容。"""
    target = path or os.environ.get("L02_M02_CONFIG") or os.path.join(L02_ROOT, "config",
                                                                      "m02.json")
    if not os.path.isfile(target):
        return {"schema": "l02.m02/1", "modes": {}}
    with open(target, "r", encoding="utf-8") as handle:
        document = json.load(handle)
    if document.get("schema") != "l02.m02/1":
        raise ValueError("unexpected M02 config schema: %r" % document.get("schema"))
    return document


def scopes_for(profile: str, config: dict | None = None) -> tuple[str, ...]:
    config = config or load_config()
    table = config.get("profiles") or {}
    if profile not in table:
        raise KeyError("unknown capability profile: %r (have %s)"
                       % (profile, sorted(table)))
    # 严格校验：profile 里不能出现 K04 未声明的 scope
    from agenthub_ws import protocol as P
    scopes = tuple(str(x) for x in table[profile])
    unknown = [s for s in scopes if s not in P.ALL_SCOPES]
    if unknown:
        raise ValueError("profile %s contains undeclared scopes %r" % (profile, unknown))
    return scopes


def minimal_scopes(tools: list[str], config: dict | None = None) -> tuple[str, ...]:
    """按实际要用的工具推导最小 scope 集，用于证明最小授权。"""
    config = config or load_config()
    needed = {TOOL_SCOPE[t] for t in tools if t in TOOL_SCOPE}
    interactive = set((config.get("profiles") or {}).get("interactive") or ())
    # 只保留配置里 interactive 档已声明的 scope，防止工具表与配置漂移
    return tuple(sorted(needed & interactive))


def guest_paths(runtime_dir: str, workspace: str = "l02-guest-01") -> dict[str, Any]:
    """与 K04 ProcessBackend 兼容的目录布局（同一条 agent，两套入口）。"""
    base = os.path.join(runtime_dir, "workspaces", workspace)
    return {
        "base": base,
        "secret": os.path.join(base, "guest.secret"),
        "capability": os.path.join(base, "capabilities.json"),
        "sandbox": os.path.join(base, "guest_sandbox"),
        "audit": os.path.join(base, "guest_audit.jsonl"),
        "actions": os.path.join(base, "guest_actions.jsonl"),
        "apps": os.path.join(base, "guest_apps.json"),
        "meta": os.path.join(base, "guest_meta.json"),
    }
