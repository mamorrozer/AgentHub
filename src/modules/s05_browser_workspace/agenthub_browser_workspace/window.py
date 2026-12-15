"""Launch and place the S05 workspace window.

The window is a Playwright persistent context with its own profile; it is
placed on a chosen monitor with ``--window-position`` first and then aligned
with ``SetWindowPos`` and verified against the monitor rectangles.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from typing import Any, Dict, Optional

from . import monitors as monitors_mod
from .errors import ErrorCode, WorkspaceError

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "node", "ui_window.mjs")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
TITLE_PREFIX = "S05 Browser Workspace"


class UiWindow(object):
    def __init__(self, proc: subprocess.Popen, log_path: str, placement: Dict[str, Any], profile: str):
        self.proc = proc
        self.log_path = log_path
        self.placement = placement
        self.profile = profile

    @property
    def pid(self) -> Optional[int]:
        return self.proc.pid if self.proc else None

    def alive(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    def close(self, timeout: int = 12) -> Dict[str, Any]:
        if not self.proc:
            return {"closed": False}
        if self.proc.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=timeout, creationflags=CREATE_NO_WINDOW)
            else:
                self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
            exited = True
        except subprocess.TimeoutExpired:
            exited = False
        return {"closed": True, "pid": self.proc.pid, "exited": exited}

    def to_dict(self) -> Dict[str, Any]:
        return {"pid": self.pid, "alive": self.alive(), "profile": self.profile,
                "log": self.log_path, "placement": self.placement}


def launch(config, service_url: str, pair_token: str, monitor: Dict[str, Any],
           width: Optional[int] = None, height: Optional[int] = None,
           margin: int = 0) -> UiWindow:
    k06 = config.resolve_k06_root()
    if not os.path.isfile(SCRIPT):
        raise WorkspaceError(ErrorCode.INTERNAL, "UI 窗口脚本缺失: %s" % SCRIPT)
    width = width or config.ui_window_width
    height = height or config.ui_window_height
    rect = monitors_mod.rect_for(monitor, width, height, margin)
    profile = os.path.join(config.var_dir, "ui-profile")
    os.makedirs(profile, exist_ok=True)
    log_path = os.path.join(config.logs_dir, "ui-window.log")
    os.makedirs(config.logs_dir, exist_ok=True)
    args = [
        config.node_exe, SCRIPT,
        "--url", service_url,
        "--profile", profile,
        "--module-root", k06,
        "--x", str(rect["x"]), "--y", str(rect["y"]),
        "--width", str(rect["width"]), "--height", str(rect["height"]),
    ]
    if os.environ.get("S05_ALLOW_EDGE_FALLBACK") == "1":
        args += ["--allow-edge-fallback", "1"]
    log_handle = open(log_path, "a", encoding="utf-8", errors="replace")
    child_env = dict(os.environ, S05_PAIR_TOKEN=pair_token)
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=log_handle, env=child_env,
                            cwd=os.path.dirname(SCRIPT), creationflags=CREATE_NO_WINDOW)
    deadline = time.time() + 40
    opened = None
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        line = proc.stdout.readline() if proc.stdout else b""
        if not line:
            time.sleep(0.1)
            continue
        text = line.decode("utf-8", "replace").strip()
        if not text:
            continue
        try:
            opened = json.loads(text)
        except ValueError:
            opened = {"event": "unparsed", "line": text[:200]}
        if opened.get("event") == "window_open":
            break
    if not opened or opened.get("event") != "window_open":
        tail = ""
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as handle:
                tail = "\n".join(handle.readlines()[-8:])
        except OSError:
            pass
        try:
            if proc.poll() is None:
                proc.kill()
        except OSError:
            pass
        raise WorkspaceError(ErrorCode.BROWSER_LAUNCH,
                             "工作空间窗口启动失败", details={"logTail": tail, "log": log_path})

    placed = monitors_mod.place_window(TITLE_PREFIX, rect, timeout=18)
    monitors = monitors_mod.probe(os.environ.get("AGENTHUB_BROWSER_MONITORS_OVERRIDE"))
    actual = placed.get("bounds") or rect
    on_target = (abs(int(actual.get("x", 0)) - int(rect["x"])) <= 8
                 and abs(int(actual.get("y", 0)) - int(rect["y"])) <= 8)
    placement = {
        "monitorIndex": monitor["index"],
        "device": monitor["device"],
        "requested": rect,
        "window": placed,
        "bounds": actual,
        "onTarget": on_target,
        "placement": monitors_mod.classify(actual, monitors.get("monitors") or [monitor]),
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    return UiWindow(proc, log_path, placement, profile)
