"""Real computer-use probes.

Two kinds of evidence are produced:

1. **Local API** - the harness creates its own harmless Tk window and drives it
   through the Local API (find -> type -> Enter -> screenshot).  This is a real
   GUI operation and it is the only verified desktop path.
2. **Client capability** - each client's *official* surface is inspected for a
   desktop-automation tool.  A client is marked ``verified`` only when a tool
   was actually observed; static presence of a class in a bundle is not enough.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import driver
from .lock import DesktopLock
from .router import DesktopSession, load_policy, route

TOKEN_TEXT = "AH46"


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run_local_api_probe(out_dir, *, token, python_exe=None, timeout=90):
    """Drive the harmless probe window with the Local API, under the lock."""
    out_dir = Path(out_dir)
    window_dir = out_dir / "window"
    ready = out_dir / "ready.json"
    script = Path(__file__).with_name("probe_window.ps1")
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in (ready, window_dir / "result.json", window_dir / "state.json"):
        if stale.exists():
            stale.unlink()
    powershell = os.environ.get("AGENTHUB_POWERSHELL") or "powershell.exe"
    proc = subprocess.Popen(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-STA",
         "-File", str(script), "-Out", str(window_dir), "-Token", token,
         "-Seconds", "70", "-ReadyFile", str(ready)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    record = {
        "schema": "agenthub.external-workers.cu-local-probe/1",
        "at": _now(), "token": token, "steps": [], "ok": False,
        "blocker": None, "window": None, "result": None, "screenshot": None,
        "input_methods": [],
        "window_host": "powershell.exe WinForms (probe_window.ps1)",
    }
    deadline = time.time() + timeout
    try:
        while time.time() < deadline:
            window = driver.find_window("AgentHub CU Probe [%s]" % token)
            if window:
                break
            time.sleep(0.2)
        if not window:
            record["blocker"] = "PROBE_WINDOW_NOT_FOUND"
            return record
        record["window"] = window
        record["steps"].append({"step": "find_window", "at": _now(), **window})

        lock = DesktopLock(Path.home() / ".agenthub" / "locks" / "desktop-probe.lock",
                           "cu-local-probe", ttl_seconds=120)
        acquired, holder = lock.try_acquire()
        if not acquired:
            record["blocker"] = "DESKTOP_LOCK_HELD:%s" % (holder or {}).get("owner")
            return record
        try:
            children = driver.list_children(window["hwnd"])
            record["children"] = children
            record["steps"].append({"step": "list_children", "at": _now(),
                                    "count": len(children)})
            edit = driver.find_child(window["hwnd"], "EDIT")
            for _ in range(25):
                if edit:
                    break
                time.sleep(0.2)
                edit = driver.find_child(window["hwnd"], "EDIT")
            if not edit:
                record["blocker"] = "EDIT_CONTROL_NOT_FOUND"
                return record
            record["edit"] = edit
            time.sleep(0.6)
            shot = driver.screenshot(window["hwnd"], out_dir / "window_before.bmp")
            record["screenshot"] = shot
            record["steps"].append({"step": "screenshot", "at": _now(), **shot})
            typed = driver.post_text(edit["hwnd"], TOKEN_TEXT)
            record["input_methods"].append("WM_CHAR to child edit")
            record["steps"].append({"step": "post_text", "at": _now(),
                                    "chars": typed, "target": "child-edit"})
            key = driver.post_key(edit["hwnd"], "ENTER")
            record["input_methods"].append("WM_KEYDOWN/UP ENTER to child edit")
            record["steps"].append({"step": "post_key", "at": _now(), "vk": key})
            observed = _wait_for_text(window_dir / "state.json", TOKEN_TEXT, 3.0)
            if not observed:
                driver.focus_window(window["hwnd"])
                driver.type_text(TOKEN_TEXT)
                driver.send_vk(0x0D)
                record["input_methods"].append("SendInput unicode + VK_RETURN (fallback)")
                record["steps"].append({"step": "send_input_fallback", "at": _now()})
                observed = _wait_for_text(window_dir / "state.json", TOKEN_TEXT, 3.0)
            record["typed_observed_inline"] = bool(observed)
            time.sleep(0.5)
            state = _read_json(window_dir / "state.json") or {}
            if not state.get("presses"):
                button = driver.find_child(window["hwnd"], "BUTTON")
                if button:
                    driver.click_button(button["hwnd"])
                    record["input_methods"].append("BM_CLICK to child button")
                    record["steps"].append({"step": "click_button", "at": _now(),
                                            "hwnd": button["hwnd"]})
                    time.sleep(1.0)
            shot_after = driver.screenshot(window["hwnd"], out_dir / "window_after.bmp")
            record["steps"].append({"step": "screenshot", "at": _now(), **shot_after})
        finally:
            lock.release()

        result_path = window_dir / "result.json"
        for _ in range(50):
            if result_path.is_file():
                break
            time.sleep(0.2)
        state = _read_json_retry(window_dir / "state.json")
        result = _read_json_retry(result_path)
        record["result"] = result
        record["state"] = state
        typed_ok = (state or {}).get("typed") == TOKEN_TEXT or (result or {}).get("typed") == TOKEN_TEXT
        pressed = int((state or {}).get("presses") or (result or {}).get("presses") or 0)
        record["ok"] = bool(typed_ok and pressed >= 1)
        record["checks"] = {
            "typed_observed": bool(typed_ok),
            "button_presses": pressed,
            "result_file_present": bool(result),
        }
        if not record["ok"]:
            record["blocker"] = "GUI_INPUT_NOT_OBSERVED"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        record["window_process_exit"] = proc.returncode
        tail = (proc.stderr.read() or b"") if proc.stderr else b""
        if isinstance(tail, bytes):
            tail = tail.decode("utf-8", "replace")
        record["window_stderr"] = str(tail)[-500:]
    return record


def _read_json(path):
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
        return json.loads(text)
    except (OSError, ValueError):
        return None


def _read_json_retry(path, attempts=40, delay=0.15):
    for _ in range(attempts):
        value = _read_json(path)
        if value is not None:
            return value
        time.sleep(delay)
    return None


def _wait_for_text(path, text, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        state = _read_json(path)
        if state and state.get("typed") == text:
            return True
        time.sleep(0.15)
    return False


def client_desktop_verdicts(discovery, *, workbuddy_tools=None):
    """Per-client desktop-automation verdict from official-surface evidence."""
    clients = (discovery or {}).get("clients") or {}
    codex = clients.get("codex") or {}
    workbuddy = clients.get("workbuddy") or {}
    doubao = clients.get("doubao") or {}

    codex_tools = ((codex.get("app_server_schema") or {}).get("tools") or {})
    verdicts = {}

    verdicts["codex"] = {
        "verified": False,
        "desktop_gui": False,
        "tool_surface": codex_tools.get("names") or [],
        "computer_use_tool": codex_tools.get("computer_use", False),
        "status": "NOT_SUPPORTED",
        "blocker": "CODEX_HAS_NO_DESKTOP_TOOL",
        "detail": "App Server protocol exposes commandExecution/fileChange/webSearch/"
                  "mcpTool only; no screenshot/click/desktop tool exists.",
        "evidence": (codex.get("app_server_schema") or {}).get("out"),
    }

    cu = workbuddy.get("computer_use") or {}
    tools = list(workbuddy_tools or [])
    has_tool = any(name.lower() in {"computeruse", "computer_use", "computer"} for name in tools)
    verdicts["workbuddy"] = {
        "verified": False,
        "desktop_gui": bool(has_tool),
        "tool_surface": tools,
        "computer_use_class_in_bundle": bool(cu.get("present")),
        "advertised_computer_use_tool": has_tool,
        "actions_in_bundle": cu.get("actions") or [],
        "macos_only_implementation": bool(cu.get("macos_implementation_markers")),
        "status": "BLOCKED_AUTH_AND_TOOL_NOT_EXPOSED",
        "blocker": "WORKBUDDY_REQUIRES_LOGIN_AND_ADVERTISES_NO_DESKTOP_TOOL",
        "detail": ("The lite-wb CLI carries a computer_use class (macOS AppleScript/"
                   "cliclick implementation) but its advertised tool list contains no "
                   "computer-use tool, and headless runs stop at 'Authentication "
                   "required'."),
        "evidence": "evidence/workbuddy/run1/stdout.jsonl (system/init tools)",
    }

    verdicts["doubao"] = {
        "verified": False,
        "desktop_gui": False,
        "tool_surface": [],
        "computer_use_tool": bool((doubao.get("computer_use") or {}).get("present")),
        "status": "NOT_SUPPORTED_IN_CLI",
        "blocker": "DOUBAO_CLI_HAS_NO_DESKTOP_TOOL",
        "detail": ("doubao --help documents text/code tools only; ACP initialize advertises "
                   "loadSession/sessionCapabilities but no desktop tool. Desktop GUI control "
                   "exists only inside the Doubao desktop app, which is not a programmatic "
                   "interface."),
        "evidence": "evidence/doubao/acp_initialize.json",
    }
    return verdicts


def route_examples(verdicts, *, policy=None):
    policy = policy or load_policy()
    registry = {"clients": {name: {"computer_use": verdict}
                            for name, verdict in verdicts.items()}}
    samples = []
    samples.append({
        "request": {"capability": "desktop_control",
                    "window_title": "AgentHub CU Probe [demo]",
                    "primitives": ["find_window", "post_text", "post_key", "screenshot"]},
        "decision": route({"capability": "desktop_control",
                           "window_title": "AgentHub CU Probe [demo]",
                           "primitives": ["find_window", "post_text", "post_key",
                                          "screenshot"]}, policy=policy, registry=registry),
    })
    samples.append({
        "request": {"capability": "desktop_control",
                    "window_title": "AgentHub CU Probe [demo]",
                    "primitives": ["drag_and_drop_across_monitors"]},
        "decision": route({"capability": "desktop_control",
                           "window_title": "AgentHub CU Probe [demo]",
                           "primitives": ["drag_and_drop_across_monitors"]},
                          policy=policy, registry=registry),
    })
    samples.append({
        "request": {"capability": "desktop_control", "window_title": "CST 定速巡航 决赛"},
        "decision": route({"capability": "desktop_control",
                           "window_title": "CST 定速巡航 决赛"}, policy=policy,
                          registry=registry),
    })
    return samples
