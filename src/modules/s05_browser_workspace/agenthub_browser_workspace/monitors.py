"""Windows display probing and window placement.

Two placement paths exist and both are reported with the same vocabulary as K06:

* the AI browser window is moved through Chrome DevTools Protocol by K06's
  ``browser_display`` (the bridge calls it);
* the S05 workspace page window is a Playwright window owned by this module,
  so it is moved with ``SetWindowPos`` on its own HWND only - never the user's
  windows, never focus stealing (``SWP_NOACTIVATE``).
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

IS_WINDOWS = os.name == "nt"

_SCREEN_SCRIPT = (
    "Add-Type -AssemblyName System.Windows.Forms;"
    "$rows = [System.Windows.Forms.Screen]::AllScreens | ForEach-Object {"
    "  [pscustomobject]@{"
    "    device=$_.DeviceName; primary=$_.Primary;"
    "    x=$_.Bounds.X; y=$_.Bounds.Y; width=$_.Bounds.Width; height=$_.Bounds.Height;"
    "    workX=$_.WorkingArea.X; workY=$_.WorkingArea.Y;"
    "    workWidth=$_.WorkingArea.Width; workHeight=$_.WorkingArea.Height"
    "  }"
    "};"
    "ConvertTo-Json -InputObject @($rows) -Depth 3 -Compress"
)


def _run_powershell(script: str, timeout_ms: int = 12000) -> Optional[str]:
    if not IS_WINDOWS:
        return None
    exe = "powershell.exe"
    try:
        completed = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command", script],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout_ms / 1000.0,
            creationflags=0x08000000,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.decode("utf-8", "replace")


def _fallback_monitors() -> List[Dict[str, Any]]:
    if IS_WINDOWS:
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            width = int(user32.GetSystemMetrics(0))
            height = int(user32.GetSystemMetrics(1))
            return [{
                "index": 0, "device": "PRIMARY", "primary": True,
                "bounds": {"x": 0, "y": 0, "width": width, "height": height},
                "workArea": {"x": 0, "y": 0, "width": width, "height": height},
            }]
        except Exception:  # noqa: BLE001
            pass
    return [{
        "index": 0, "device": "virtual", "primary": True,
        "bounds": {"x": 0, "y": 0, "width": 1280, "height": 800},
        "workArea": {"x": 0, "y": 0, "width": 1280, "height": 760},
    }]


def probe(override: Optional[str] = None) -> Dict[str, Any]:
    """Enumerate monitors. ``override`` is a JSON array, used by tests."""
    source = "live"
    raw = None
    if override:
        try:
            parsed = json.loads(override)
            if isinstance(parsed, list):
                raw, source = parsed, "override"
        except ValueError:
            raw = None
    if raw is None:
        out = _run_powershell(_SCREEN_SCRIPT)
        if out:
            try:
                parsed = json.loads(out.strip())
                raw = parsed if isinstance(parsed, list) else [parsed]
            except ValueError:
                raw = None
    if not raw:
        return {"ok": False, "source": "fallback", "monitors": _fallback_monitors()}
    monitors: List[Dict[str, Any]] = []
    for index, item in enumerate(raw):
        monitors.append({
            "index": index,
            "device": str(item.get("device") or "DISPLAY%d" % (index + 1)),
            "primary": bool(item.get("primary")),
            "bounds": {
                "x": int(item.get("x") or 0), "y": int(item.get("y") or 0),
                "width": int(item.get("width") or 0), "height": int(item.get("height") or 0),
            },
            "workArea": {
                "x": int(item.get("workX") or 0), "y": int(item.get("workY") or 0),
                "width": int(item.get("workWidth") or item.get("width") or 0),
                "height": int(item.get("workHeight") or item.get("height") or 0),
            },
        })
    return {"ok": True, "source": source, "monitors": monitors}


def _intersects(a: Dict[str, int], b: Dict[str, int]) -> bool:
    return (a["x"] < b["x"] + b["width"] and b["x"] < a["x"] + a["width"]
            and a["y"] < b["y"] + b["height"] and b["y"] < a["y"] + a["height"])


def classify(bounds: Dict[str, Any], monitors: List[Dict[str, Any]]) -> Dict[str, Any]:
    rect = {
        "x": int(bounds.get("x", bounds.get("left", 0))),
        "y": int(bounds.get("y", bounds.get("top", 0))),
        "width": int(bounds.get("width") or 0),
        "height": int(bounds.get("height") or 0),
    }
    on_primary = None
    on_secondary = None
    for monitor in monitors:
        if not _intersects(rect, monitor["bounds"]):
            continue
        if monitor["primary"]:
            on_primary = monitor
        else:
            on_secondary = monitor
    if len(monitors) >= 2:
        if on_secondary is not None:
            mode, placed = "real_dual_verified", "secondary:%s" % on_secondary["device"]
        elif on_primary is not None:
            mode, placed = "real_dual_available_not_used", "primary:%s" % on_primary["device"]
        else:
            mode, placed = "real_dual_offscreen", "offscreen"
    else:
        mode = "single_screen_simulated"
        placed = ("primary:%s" % on_primary["device"]) if on_primary else "offscreen"
    return {
        "monitorCount": len(monitors),
        "mode": mode,
        "placedOn": placed,
        "simulated": len(monitors) < 2,
    }


def choose(monitors: List[Dict[str, Any]], prefer: str = "secondary") -> Optional[Dict[str, Any]]:
    if not monitors:
        return None
    secondary = [m for m in monitors if not m["primary"]]
    primary = [m for m in monitors if m["primary"]]
    if prefer == "primary":
        return primary[0] if primary else monitors[0]
    return secondary[0] if secondary else (primary[0] if primary else monitors[0])


def rect_for(monitor: Dict[str, Any], width: int, height: int, margin: int = 0) -> Dict[str, int]:
    work = monitor["workArea"]
    width = max(320, min(int(width), work["width"] - 2 * margin))
    height = max(240, min(int(height), work["height"] - 2 * margin))
    return {"x": work["x"] + margin, "y": work["y"] + margin, "width": width, "height": height}


# ---------------------------------------------------------------------------
# Window enumeration / placement (own windows only)
# ---------------------------------------------------------------------------

def enable_dpi_awareness() -> None:
    if not IS_WINDOWS:
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except Exception:  # noqa: BLE001
        pass


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def list_windows(contains: str = "") -> List[Dict[str, Any]]:
    if not IS_WINDOWS:
        return []
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    rows: List[Dict[str, Any]] = []
    needle = (contains or "").lower()

    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_RECT)]
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    user32.EnumWindows.argtypes = [callback_type, ctypes.c_void_p]

    def _callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 2)
        user32.GetWindowTextW(hwnd, buffer, length + 2)
        title = buffer.value
        if needle and needle not in title.lower():
            return True
        rect = _RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        rows.append({
            "hwnd": int(hwnd),
            "title": title,
            "pid": int(pid.value),
            "bounds": {
                "x": rect.left, "y": rect.top,
                "width": rect.right - rect.left, "height": rect.bottom - rect.top,
            },
        })
        return True

    user32.EnumWindows(callback_type(_callback), None)
    return rows


def place_window(title_contains: str, rect: Dict[str, int], timeout: float = 12.0) -> Dict[str, Any]:
    """Move one of our own windows onto ``rect``; verify the result."""
    if not IS_WINDOWS:
        return {"placed": False, "reason": "not-windows"}
    enable_dpi_awareness()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.SetWindowPos.restype = ctypes.c_bool
    SWP_NOZORDER, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0004, 0x0010, 0x0040

    deadline = time.time() + timeout
    window = None
    while time.time() < deadline:
        matches = [w for w in list_windows(title_contains)]
        if matches:
            window = matches[0]
            break
        time.sleep(0.3)
    if not window:
        return {"placed": False, "reason": "window-not-found", "titleContains": title_contains}

    ok = False
    for _attempt in range(3):
        ok = bool(user32.SetWindowPos(ctypes.c_void_p(window["hwnd"]), None,
                                      int(rect["x"]), int(rect["y"]),
                                      int(rect["width"]), int(rect["height"]),
                                      SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW))
        time.sleep(0.6)
        window = next((w for w in list_windows(title_contains) if w["hwnd"] == window["hwnd"]), window)
        if (abs(window["bounds"]["x"] - rect["x"]) <= 8
                and abs(window["bounds"]["width"] - rect["width"]) <= 8):
            break
    return {
        "placed": bool(ok),
        "hwnd": window["hwnd"],
        "title": window["title"],
        "requested": rect,
        "bounds": window["bounds"],
        "tolerancePx": 8,
    }


def close_window(hwnd: int) -> bool:
    """Post WM_CLOSE to one of our own windows."""
    if not IS_WINDOWS or not hwnd:
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    user32.PostMessageW.restype = ctypes.c_bool
    return bool(user32.PostMessageW(ctypes.c_void_p(hwnd), 0x0010, 0, 0))
