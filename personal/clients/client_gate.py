# -*- coding: utf-8 -*-
"""客户端动态启用闸门（TASK43）。

不再把 Codex / WorkBuddy / OpenCode 写成永久依赖或永久禁用：

* 每次派发都读当前能力（可执行文件是否存在、是否有已证实的非交互接口）；
* 项目/机器可以选择启用，配置放在运行区 ``panel/client_enable.json``，
  形如 ``{"codex": {"enabled": true, "executable": "D:\\\\tools\\\\codex.exe"}}``；
* 默认只信任已实测可用的链路（antigravity / doubao / local），
  其余客户端**默认关闭**，显式启用且能力存在时才参与调度；
* WorkBuddy 没有已证实的非交互接口，启用也只会得到 ``MANUAL_REQUIRED``。
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from personal import runtime

CONFIG_NAME = "client_enable.json"

# 默认开启（已实测可用，失败也会 fail-closed）
DEFAULT_ON = ("antigravity", "doubao", "local")
# 需显式启用（可选客户端）
OPT_IN = ("codex", "opencode", "workbuddy")

EXECUTABLE_ENV = {
    "codex": "AGENTHUB_CODEX_EXE",
    "opencode": "AGENTHUB_OPENCODE_EXE",
    "doubao": "AGENTHUB_DOUBAO_EXE",
    "workbuddy": "AGENTHUB_WORKBUDDY_EXE",
}


def config_path() -> Path:
    return runtime.data_root() / "panel" / CONFIG_NAME


def load_config() -> dict:
    path = config_path()
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def settings(agent: str) -> dict:
    entry = load_config().get(agent)
    return entry if isinstance(entry, dict) else {}


def locate(agent: str) -> str | None:
    override = str(settings(agent).get("executable") or "").strip()
    if not override:
        override = os.environ.get(EXECUTABLE_ENV.get(agent, ""), "").strip()
    if override:
        return override if Path(override).exists() else None
    if agent == "local":
        return None
    found = shutil.which(agent)
    return str(Path(found).resolve()) if found else None


def enabled(agent: str) -> tuple[bool, str]:
    """返回 (是否启用, 原因)。未显式配置时按默认策略。

    C-007: the single authoritative policy is consulted first.  A local
    ``client_enable.json`` entry or environment flag is only an input; it can
    never turn a globally forbidden client back on.
    """
    try:
        from personal import authorization

        decision = authorization.decide(
            client=str(agent or "").strip().lower(), entrypoint="worker",
            origin="client_gate", allow_deferred_model=True)
        if not decision["allowed"]:
            return False, decision["code"]
    except Exception as exc:  # noqa: BLE001 - gate unavailable => deny
        return False, "AUTHORIZATION_UNAVAILABLE:%s" % type(exc).__name__
    cfg = settings(agent)
    if "enabled" in cfg:
        if bool(cfg.get("enabled")):
            return True, "PROJECT_CONFIG_ENABLED"
        return False, "PROJECT_CONFIG_DISABLED"
    env_key = "AGENTHUB_ENABLE_%s" % agent.upper()
    env_val = os.environ.get(env_key, "").strip().lower()
    if env_val:
        return env_val in {"1", "on", "true", "yes"}, ("ENV_ENABLED" if env_val in {"1", "on", "true", "yes"} else "ENV_DISABLED")
    if agent in DEFAULT_ON:
        return True, "DEFAULT_ON"
    return False, "OPT_IN_NOT_ENABLED"


def capability(agent: str) -> dict:
    """轻量能力探测：只做路径存在性判断，不启动客户端、不读凭据。"""
    exe = locate(agent)
    headless = agent in {"antigravity", "doubao", "codex", "opencode", "local"}
    if agent == "workbuddy":
        headless = False
    status = "READY" if (exe or agent in {"local", "antigravity"}) and headless else (
        "NO_HEADLESS_INTERFACE" if not headless else "EXECUTABLE_NOT_FOUND")
    return {"agent": agent, "executable": exe, "headless_interface": headless,
            "status": status}


def matrix() -> dict:
    items = {}
    for agent in DEFAULT_ON + OPT_IN:
        ok, reason = enabled(agent)
        cap = capability(agent)
        items[agent] = {"enabled": ok, "reason": reason, **cap}
    return {"schema": "agenthub.clients.gate/1", "config": str(config_path()), "agents": items}
