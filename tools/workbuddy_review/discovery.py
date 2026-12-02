# -*- coding: utf-8 -*-
"""Read-only discovery for the WorkBuddy / CodeBuddy headless CLI.

Rules enforced here:
* only file existence and ``--version``/``--help`` are executed;
* no credential, cookie, token or account file is opened;
* no model task is started;
* a detected binary is *not* evidence of login or of a usable request.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

VERSION = "1.0"

CLI_RELATIVE = (
    ("resources", "app.asar.unpacked", "cli", "dist", "codebuddy-lite-wb.mjs"),
    ("resources", "app.asar.unpacked", "cli", "dist", "codebuddy-headless.js"),
    ("resources", "app.asar.unpacked", "cli", "bin", "codebuddy"),
)

CONFIG_DIRS = (
    ("APPDATA", "WorkBuddy"),
    ("APPDATA", "CodeBuddy"),
    ("USERPROFILE", ".codebuddy"),
    ("USERPROFILE", ".workbuddy"),
)


def _first_file(paths):
    for path in paths:
        if path and Path(path).is_file():
            return str(Path(path).resolve())
    return None


def workbuddy_exe():
    local = os.environ.get("LOCALAPPDATA", "")
    candidates = [os.environ.get("AGENTHUB_WORKBUDDY_EXE")]
    if local:
        candidates.append(str(Path(local) / "Programs" / "WorkBuddy" / "WorkBuddy.exe"))
    candidates.append(shutil.which("WorkBuddy.exe") or shutil.which("workbuddy"))
    return _first_file(candidates)


def codebuddy_cli():
    local = os.environ.get("LOCALAPPDATA", "")
    candidates = [os.environ.get("AGENTHUB_WORKBUDDY_CLI")]
    if local:
        base = Path(local) / "Programs" / "WorkBuddy"
        candidates.extend(str(base.joinpath(*parts)) for parts in CLI_RELATIVE)
    return _first_file(candidates)


def node_exe():
    program_files = os.environ.get("ProgramFiles", "")
    candidates = [os.environ.get("AGENTHUB_NODE_EXE")]
    if program_files:
        candidates.append(os.path.join(program_files, "nodejs", "node.exe"))
    candidates.append(shutil.which("node"))
    return _first_file(candidates)


def _run(argv, timeout=8):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              errors="replace", timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ran": False, "exit_code": None, "stdout": "", "error": type(exc).__name__}
    return {"ran": True, "exit_code": proc.returncode,
            "stdout": (proc.stdout or "").strip()[:400],
            "stderr": (proc.stderr or "").strip()[:200]}


def _config_presence():
    present = {}
    for env_name, leaf in CONFIG_DIRS:
        root = os.environ.get(env_name, "")
        if not root:
            continue
        path = Path(root) / leaf
        present["%s/%s" % (env_name, leaf)] = path.is_dir()
    return present


def discover(*, probe_version=True):
    """Return a machine-readable status document.  Never raises."""
    exe = workbuddy_exe()
    cli = codebuddy_cli()
    node = node_exe()
    version = None
    if probe_version and cli and node:
        # ``--version`` is the only command executed; it is documented as
        # non-interactive.  A failure is recorded, not retried.
        version = _run([node, cli, "--version"])
    return {
        "schema": "agenthub.workbuddy-review.discovery/1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "generator": "D01 workbuddy_review %s" % VERSION,
        "desktop_exe": exe,
        "codebuddy_cli": cli,
        "node": node,
        "headless_ready": bool(cli and node),
        "version_probe": version,
        "config_presence_only": _config_presence(),
        "login_state": "UNKNOWN",
        "login_note": "配置目录存在只说明客户端装过，不等于已登录；登录状态只由一次真实运行的上报决定。",
        "credential_read": False,
        "model_request_issued": False,
    }
