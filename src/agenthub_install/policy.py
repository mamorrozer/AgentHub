"""G06 interpreter policy: prefer a user-installed official Python; never silently depend on the
WorkBuddy-bundled interpreter or a copied developer venv.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

WORKBUDDY_MARKERS = (".workbuddy", "\\workbuddy", "workbuddy\\binaries")
AGENT_RUNTIME_MARKERS = ("sandbox_runtime", "\\doubao\\", "user data\\doubao")
DEV_MARKERS = ("\\agent_mode\\workspace", "\\lab\\agenthub", "\\product\\candidate")
# H07: only the official CPython releases this candidate was tested with.
MIN_VERSION = (3, 12)
SUPPORTED_MINORS = (12, 13)
MAX_VERSION_EXCLUSIVE = (3, 14)
VERSION_HINT = ("需要官方 CPython 3.12 或 3.13（https://www.python.org/downloads/windows/ ，"
                "安装时勾选 Add python.exe to PATH）")


def version_supported(version_text: str) -> tuple[bool, str]:
    """Return (supported, code). 3.12/3.13 pass; older and newer fail explicitly."""
    version = version_tuple(version_text)
    if version < MIN_VERSION:
        return False, "VERSION_TOO_OLD"
    if version >= MAX_VERSION_EXCLUSIVE:
        return False, "VERSION_UNSUPPORTED"
    if version[1] not in SUPPORTED_MINORS:
        return False, "VERSION_UNSUPPORTED"
    return True, "OK"


def version_tuple(text: str) -> tuple[int, int, int]:
    parts = (text or "0.0.0").split(".")[:3]
    nums = []
    for part in parts:
        digits = "".join(ch for ch in part if ch.isdigit())
        nums.append(int(digits or 0))
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums[:3])


def classify(path: str) -> dict:
    value = str(path or "").replace("/", "\\").lower()
    if not value:
        return {"family": "UNKNOWN", "reason": "EMPTY_PATH"}
    if any(marker in value for marker in WORKBUDDY_MARKERS):
        return {"family": "WORKBUDDY_BUNDLED", "reason": "WORKBUDDY_PATH"}
    if any(marker in value for marker in AGENT_RUNTIME_MARKERS):
        return {"family": "AGENT_RUNTIME_BUNDLED", "reason": "AGENT_SANDBOX_PATH"}
    if any(marker in value for marker in DEV_MARKERS):
        return {"family": "DEVELOPER_WORKSPACE", "reason": "DEV_PATH"}
    official_markers = ("\\program files\\python", "\\program files (x86)\\python",
                        "\\appdata\\local\\programs\\python", "\\python3", "\\python313", "\\python312")
    if any(marker in value for marker in official_markers):
        return {"family": "OFFICIAL", "reason": "PYTHON_ORG_LAYOUT"}
    return {"family": "UNKNOWN", "reason": "UNRECOGNIZED_LAYOUT"}


def probe(path: str, timeout: float = 15.0) -> dict:
    exe = str(path)
    if not Path(exe).is_file() and shutil.which(exe) is None:
        return {"ok": False, "error": "NOT_FOUND", "path": exe}
    code = "import json,sys;print(json.dumps({'version':sys.version.split()[0],'executable':sys.executable,'prefix':sys.prefix,'base':sys.base_prefix}))"
    try:
        proc = subprocess.run([exe, "-c", code], capture_output=True, text=True,
                              timeout=timeout, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": "%s:%s" % (type(exc).__name__, exc), "path": exe}
    if proc.returncode != 0:
        return {"ok": False, "error": "EXIT_%d" % proc.returncode, "path": exe,
                "stderr": (proc.stderr or "")[-400:]}
    try:
        info = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "error": "BAD_OUTPUT", "path": exe}
    info.update({"ok": True, "path": exe, **classify(info.get("executable") or exe)})
    supported, code = version_supported(info["version"])
    info["supported_version"] = supported
    info["version_error"] = None if supported else code
    info["meets_min_version"] = version_tuple(info["version"]) >= MIN_VERSION
    return info


def _launcher_candidates() -> list[tuple[str, str]]:
    out = []
    py = shutil.which("py")
    if py:
        for selector in ("-3.13", "-3.12", "-3"):
            try:
                proc = subprocess.run([py, selector, "-c", "import sys;print(sys.executable)"],
                                      capture_output=True, text=True, timeout=10, encoding="utf-8",
                                      errors="replace")
                if proc.returncode == 0 and proc.stdout.strip():
                    out.append(("py%s" % selector, proc.stdout.strip().splitlines()[-1]))
            except (OSError, subprocess.TimeoutExpired):
                pass
    which = shutil.which("python")
    if which:
        out.append(("PATH:python", which))
    return out


def select(explicit: str | None = None, env: dict | None = None, *, allow_bundled: bool = False,
           probe_fn=probe) -> dict:
    env = dict(os.environ if env is None else env)
    rejected, considered = [], []
    queue = []
    if explicit:
        queue.append(("explicit", explicit))
    if env.get("AGENTHUB_PYTHON"):
        queue.append(("env:AGENTHUB_PYTHON", env["AGENTHUB_PYTHON"]))
    queue.extend(_launcher_candidates())
    for source, path in queue:
        info = probe_fn(path)
        if not info.get("ok"):
            rejected.append({"source": source, "path": path, "error": info.get("error")})
            continue
        info["source"] = source
        considered.append(info)
        family = info.get("family")
        supported, code = version_supported(info.get("version") or "")
        if not supported:
            rejected.append({"source": source, "path": path, "error": "%s:%s" % (code, info.get("version")),
                             "hint": VERSION_HINT})
            continue
        if family == "WORKBUDDY_BUNDLED" and not allow_bundled:
            rejected.append({"source": source, "path": path, "error": "WORKBUDDY_REJECTED",
                             "hint": "请安装官方 Python 3.12/3.13 并加入 PATH；不要依赖 WorkBuddy 自带解释器"})
            continue
        if family in ("AGENT_RUNTIME_BUNDLED", "DEVELOPER_WORKSPACE") and not allow_bundled:
            rejected.append({"source": source, "path": path, "error": "%s_REJECTED" % family,
                             "hint": "该解释器属于沙箱/开发机运行时，不是用户自己的官方 Python；"
                                     "请安装 python.org 版本，或仅在模拟验证时使用 --allow-bundled-python"})
            continue
        return {"status": "OK", "chosen": info, "source": source, "considered": considered,
                "rejected": rejected,
                "simulated": family in ("AGENT_RUNTIME_BUNDLED", "DEVELOPER_WORKSPACE", "WORKBUDDY_BUNDLED"),
                "rule": "explicit > AGENTHUB_PYTHON > py -3.13 > py -3.12 > py -3 > PATH python；"
                        "只接受 3.12/3.13 官方解释器；默认拒绝 WorkBuddy/沙箱/开发机解释器"}
    return {"status": "BLOCKED", "chosen": None, "considered": considered, "rejected": rejected,
            "error": "NO_USABLE_PYTHON",
            "hint": VERSION_HINT + "，或传 --python <path>"}


def venv_python(root) -> Path:
    return Path(root).resolve() / ".venv" / "Scripts" / "python.exe"


def venv_marker(root) -> Path:
    return Path(root).resolve() / ".venv" / ".agenthub-venv.json"


def read_marker(root) -> dict:
    path = venv_marker(root)
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def venv_matches(root, chosen: dict) -> bool:
    marker = read_marker(root)
    return bool(marker) and marker.get("base_executable") == chosen.get("executable") and \
        marker.get("base_version") == chosen.get("version")
