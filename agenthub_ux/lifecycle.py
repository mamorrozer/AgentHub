# -*- coding: utf-8 -*-
"""Start / stop / restart / open, reusing the shipped ``scripts/l05_ctl.py``.

This module never starts a second scheduler and never touches authorization.
It only wraps the existing console process and records what it did in
``data/ux/lifecycle.json`` so the page can show the last action honestly.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

from . import identity, paths

SCHEMA = "agenthub.ux.lifecycle/1"
TIMEOUT_BOOTSTRAP = 120
TIMEOUT_CTL = 90


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def _spawn_env(port: int) -> dict:
    env = dict(os.environ)
    env["AGENTHUB_PANEL_PORT"] = str(int(port))
    env["AGENTHUB_DATA_DIR"] = str(paths.data_root())
    # Keep the two roots aligned unless the user explicitly split them.
    env.setdefault("L05_DATA_DIR", str(paths.l05_data_root()))
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _run(cmd: list[str], port: int, timeout: int) -> dict:
    try:
        proc = subprocess.run(cmd, cwd=str(paths.APP_ROOT), env=_spawn_env(port),
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": None, "stdout": "",
                "error": "命令超时（%ss）" % timeout}
    except OSError as exc:
        return {"ok": False, "returncode": None, "stdout": "", "error": str(exc)}
    return {"ok": proc.returncode == 0, "returncode": proc.returncode,
            "stdout": (proc.stdout or "").strip(), "stderr": (proc.stderr or "").strip()}


def _health(port: int) -> bool:
    """The console root page answers 200 and contains L05 (it sets the cookie)."""
    try:
        with urllib.request.urlopen(paths.panel_url(port) + "/", timeout=2.0) as resp:
            if resp.status == 200:
                body = resp.read(2048)
                return b"L05" in body or b"AgentHub" in body
    except Exception:  # noqa: BLE001 - not running / not reachable
        return False
    return False


def _pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid],
                                 capture_output=True, text=True, timeout=8,
                                 encoding="utf-8", errors="replace")
            return str(pid) in (out.stdout or "")
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def read_pid() -> dict:
    try:
        doc = json.loads(paths.pid_file().read_text(encoding="utf-8-sig"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def _remember(action: str, ok: bool, detail: str = "", extra: dict | None = None) -> None:
    try:
        paths.ensure_state_dir()
        record = {"schema": SCHEMA, "action": action, "ok": bool(ok),
                  "detail": detail, "at": identity.now(),
                  "version": identity.identity().get("version"),
                  "port": paths.panel_port()}
        record.update(extra or {})
        (paths.state_dir() / "lifecycle.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def last_action() -> dict:
    try:
        doc = json.loads((paths.state_dir() / "lifecycle.json").read_text(encoding="utf-8-sig"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


# --------------------------------------------------------------------------
# facts
# --------------------------------------------------------------------------
def preflight() -> list[dict]:
    checks = []

    def add(cid, label, ok, detail, level="FAIL"):
        checks.append({"id": cid, "label": label, "status": "OK" if ok else level,
                       "detail": detail})

    py = paths.venv_python()
    add("venv", "Python 运行环境", bool(py),
        str(py) if py else "缺少 .venv；先运行 install.cmd（官方 Python 3.12）")
    add("cli", "核心 CLI", paths.personal_cli().is_file(),
        paths.rel(paths.personal_cli()))
    add("panel", "控制台服务", paths.panel_server().is_file(),
        paths.rel(paths.panel_server()))
    add("ctl", "启停脚本", paths.l05_ctl().is_file(), paths.rel(paths.l05_ctl()))
    add("data", "数据目录可写", paths.writable(paths.data_root()), str(paths.data_root()))
    return checks


def status() -> dict:
    port = paths.panel_port()
    pid_doc = read_pid()
    pid = int(pid_doc.get("pid") or 0)
    alive = _pid_alive(pid)
    healthy = _health(port)
    if healthy:
        state = "RUNNING"
    elif alive:
        state = "STARTING_OR_STALE"
    else:
        state = "STOPPED"
    return {
        "schema": SCHEMA,
        "state": state,
        "running": healthy,
        "pid": pid or None,
        "pid_alive": alive,
        "port": port,
        "url": paths.panel_url(port),
        "start_page": paths.panel_url(port) + "/start.html",
        "workspace_url": paths.panel_url(port) + "/?view=workspace",
        "started_at": identity.human_time(pid_doc.get("started_at")),
        "log": str(paths.panel_log()),
        "log_exists": paths.panel_log().is_file(),
        "last_action": last_action(),
    }


# --------------------------------------------------------------------------
# lifecycle
# --------------------------------------------------------------------------
def start(open_browser: bool = True, port: int | None = None) -> dict:
    port = int(port or paths.panel_port())
    current = status()
    if current["running"]:
        if open_browser:
            open_page("start")
        return {"ok": True, "already_running": True, "url": current["start_page"],
                "message": "控制台已在运行，已打开使用首页", "status": current}
    failed = [c for c in preflight() if c["status"] == "FAIL"]
    if failed:
        detail = "; ".join("%s: %s" % (c["label"], c["detail"]) for c in failed)
        _remember("start", False, detail)
        return {"ok": False, "error": "启动前检查未通过", "detail": detail,
                "fix": "运行 install.cmd 后再试；缺失文件时重新解压发行包", "checks": failed}

    boot = paths.bootstrap_script()
    if boot.is_file():
        result = _run([paths.python_executable(), "-B", "-X", "utf8", str(boot),
                       "--root", str(paths.APP_ROOT)], port, TIMEOUT_BOOTSTRAP)
        if not result["ok"]:
            _remember("start", False, "首次初始化失败: %s" % result.get("error", ""))
            return {"ok": False, "error": "首次初始化失败（first_run_bootstrap）",
                    "detail": (result.get("stderr") or result.get("stdout") or "")[-1200:],
                    "fix": "查看 scripts/state/first_run_bootstrap.log 或重跑 install.cmd"}

    result = _run([paths.python_executable(), "-B", "-X", "utf8", str(paths.l05_ctl()),
                   "--port", str(port), "start", "--no-open"], port, TIMEOUT_CTL)
    if not result["ok"]:
        detail = (result.get("stderr") or result.get("stdout") or result.get("error") or "")
        fix = "端口被占用时：set AGENTHUB_PANEL_PORT=8781 后重试"
        _remember("start", False, detail[-600:])
        return {"ok": False, "error": "控制台启动失败", "detail": detail[-1200:],
                "fix": fix, "port": port}

    if open_browser:
        open_page("start")
    _remember("start", True, "started", {"port": port})
    return {"ok": True, "url": paths.panel_url(port) + "/start.html",
            "message": "控制台已启动", "status": status()}


def stop() -> dict:
    result = _run([paths.python_executable(), "-B", "-X", "utf8", str(paths.l05_ctl()),
                   "stop"], paths.panel_port(), TIMEOUT_CTL)
    ok = result["ok"]
    _remember("stop", ok, (result.get("stdout") or result.get("error") or "")[-300:])
    if not ok:
        return {"ok": False, "error": "停止失败",
                "detail": (result.get("stderr") or result.get("stdout") or result.get("error") or "")[-600:],
                "fix": "若面板不是由 start.cmd 启动，请在任务管理器结束 python.exe，或重跑 agenthub.cmd doctor"}
    return {"ok": True, "message": "已停止", "status": status()}


def restart(open_browser: bool = True, port: int | None = None) -> dict:
    port = int(port or paths.panel_port())
    stop_result = stop()
    deadline = time.time() + 12
    while time.time() < deadline and _health(port):
        time.sleep(0.4)
    result = start(open_browser=open_browser, port=port)
    result["stopped"] = stop_result.get("ok")
    return result


# --------------------------------------------------------------------------
# opening
# --------------------------------------------------------------------------
def open_page(view: str = "start") -> bool:
    url = paths.panel_url()
    if view == "start":
        url += "/start.html"
    elif view:
        url += "/?view=" + view
    try:
        os.startfile(url)  # type: ignore[attr-defined] - Windows shell open
        return True
    except AttributeError:
        return webbrowser.open(url)
    except OSError:
        try:
            return webbrowser.open(url)
        except Exception:  # noqa: BLE001
            return False


_BROWSER_CANDIDATES = [
    r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
    r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
]


def find_browser() -> str | None:
    for raw in _BROWSER_CANDIDATES:
        candidate = os.path.expandvars(raw)
        if candidate and Path(candidate).is_file():
            return candidate
    for name in ("msedge", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    return None


def open_workspace_window() -> dict:
    """Open the workspace view in its own browser window (no second server)."""
    url = paths.panel_url() + "/?view=workspace"
    browser = find_browser()
    if browser:
        try:
            flags = 0
            if os.name == "nt":
                flags = subprocess.CREATE_NEW_PROCESS_GROUP
            subprocess.Popen([browser, "--new-window", url], close_fds=True,
                             creationflags=flags)
            _remember("open-workspace", True, browser)
            return {"ok": True, "browser": browser, "url": url,
                    "message": "已在独立浏览器窗口打开工作空间"}
        except OSError as exc:
            _remember("open-workspace", False, str(exc))
            return {"ok": False, "error": "浏览器启动失败: %s" % exc,
                    "url": url, "fix": "手动在浏览器打开上面的地址"}
    opened = webbrowser.open_new(url)
    _remember("open-workspace", bool(opened), "default-browser")
    return {"ok": bool(opened), "browser": "default", "url": url,
            "message": "已用默认浏览器打开" if opened else "无法自动打开浏览器，请手动访问该地址"}


# --------------------------------------------------------------------------
# deferred actions used by the Panel
# --------------------------------------------------------------------------
_HELPER = "scripts/ux_restart.py"


def schedule(action: str) -> dict:
    """Run stop/restart *after* the HTTP response, outside the process tree.

    The helper is started detached and stops the console by PID only (not the
    whole tree), so the helper itself survives to start the new instance.
    """
    if action not in ("stop", "restart"):
        raise ValueError("不支持的后台动作: %s" % action)
    helper = paths.APP_ROOT / _HELPER
    if not helper.is_file():
        return {"ok": False, "error": "缺少 %s" % _HELPER}
    pid = int(read_pid().get("pid") or 0) or int(status().get("pid") or 0)
    log = paths.ensure_state_dir() / ("%s.log" % action)
    flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
             if os.name == "nt" else 0)
    try:
        out = log.open("a", encoding="utf-8")
        subprocess.Popen([paths.python_executable(), "-B", "-X", "utf8", str(helper),
                          "--action", action, "--port", str(paths.panel_port()),
                          "--pid", str(pid)],
                         cwd=str(paths.APP_ROOT), env=_spawn_env(paths.panel_port()),
                         stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                         close_fds=True, creationflags=flags)
        out.close()
    except OSError as exc:
        return {"ok": False, "error": str(exc),
                "fix": "改在命令行运行 agenthub.cmd %s" % action}
    _remember("schedule-" + action, True, "helper=%s pid=%s" % (_HELPER, pid))
    return {"ok": True, "scheduled": action, "log": str(log), "pid": pid or None,
            "message": ("已安排重启，约 3 秒后控制台会重新打开" if action == "restart"
                        else "已安排停止，界面稍后断开属正常")}


def doctor_summary() -> dict:
    from . import doctor
    return doctor.run()
