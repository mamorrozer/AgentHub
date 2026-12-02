"""Exact CLI command construction for approved test/local clients.

These builders are deliberately data-only.  They do not execute the command.
The Host broker receives the exact argv and must authorize it against a
prepared grant before any process is created.
"""

from __future__ import annotations

import os
import re

_SAFE_ENV_KEYS = (
    "PATH", "SystemRoot", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE",
    "LOCALAPPDATA", "APPDATA", "PYTHONUTF8", "PYTHONIOENCODING",
)
_SENSITIVE_ENV = re.compile(
    r"(?i)(TOKEN|PASSWORD|PASSWD|SECRET|COOKIE|AUTH|API_KEY|APIKEY|"
    r"ACCESS_KEY|PRIVATE_KEY|CREDENTIAL|BEARER)"
)


def build_opencode_argv(config, *, cwd, prompt, session_id=None, task_id=None):
    exe = str(config["executable"])
    prefix = [str(item) for item in config.get("argv_prefix", [])]
    argv = [exe] + prefix + [
        "--pure", "--print-logs", "--log-level", "WARN", "run",
        "--dir", str(cwd),
        "--agent", str(config.get("agent", "ah_synthetic_worker")),
    ]
    if session_id:
        argv += ["--session", str(session_id)]
    argv += [
        "--format", "json",
        "--model", str(config["model"]),
        "--title", str(config.get("title") or ("AgentHub worker %s" % (task_id or "synthetic"))),
        "--", str(prompt),
    ]
    return argv


def build_doubao_argv(config, *, cwd, prompt, session_id=None):
    exe = str(config["executable"])
    prefix = [str(item) for item in config.get("argv_prefix", [])]
    argv = [exe] + prefix + ["-C", str(cwd)]
    if session_id:
        argv += ["--resume", str(session_id)]
    argv += ["-p", str(prompt)]
    if config.get("model"):
        argv += ["--model", str(config["model"])]
    argv += [
        "--effort", str(config.get("effort", "low")),
        "--permission-mode", str(config.get("permission_mode", "ask_always")),
        "--output-format", "json",
    ]
    return argv


def build_environment(config, *, test_only=False):
    env = {}
    for key in _SAFE_ENV_KEYS:
        if key in os.environ:
            env[key] = os.environ[key]
    for key in config.get("env_allowlist", []):
        if not isinstance(key, str) or not key:
            raise ValueError("env_allowlist entries must be non-empty strings")
        if _SENSITIVE_ENV.search(key):
            raise ValueError("env_allowlist must not include credential-bearing names")
        if key in os.environ:
            env[key] = os.environ[key]
    synthetic = config.get("synthetic_env") or {}
    if test_only:
        for key, value in synthetic.items():
            if not isinstance(key, str) or not key.startswith("AH_SYNTH_"):
                raise ValueError("only AH_SYNTH_* variables may be injected in test mode")
            env[key] = str(value)
    for key, value in (config.get("env_extra") or {}).items():
        if not isinstance(key, str) or not key:
            raise ValueError("env_extra keys must be non-empty strings")
        if _SENSITIVE_ENV.search(key):
            raise ValueError("env_extra must not include credential-bearing names")
        env[key] = str(value)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env
