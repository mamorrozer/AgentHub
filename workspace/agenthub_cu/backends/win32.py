"""Windows 原生后端（Win32 + GDI + UI Automation 桥）。

行为约束：
- 默认只投递窗口消息（PostMessage），不调用 SetForegroundWindow、不移动系统光标，
  因此不会抢占主机前台焦点；
- 截图只截目标窗口（PrintWindow + PW_RENDERFULLCONTENT），不抓整屏；
- 只有显式开启 allow_foreground 且运行在隔离客体时，才允许 SendInput 兜底；
- 每次输入前后都做窗口身份校验（hwnd/pid/title 不变）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import struct
import subprocess
import time
import zlib
from pathlib import Path

from ..errors import CuError, PolicyDenied, TargetError
from .base import (STATUS_NATIVE, STATUS_UNSUPPORTED, Backend, tool_capability)

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A
WM_MOUSEHWHEEL = 0x020E
WM_SETTEXT = 0x000C
WM_CLEAR = 0x0303
EM_SETSEL = 0x00B1
BM_CLICK = 0x00F5
MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002
MK_MBUTTON = 0x0010

PW_RENDERFULLCONTENT = 0x00000002
SW_RESTORE = 9
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

VK = {
    "ENTER": 0x0D, "RETURN": 0x0D, "TAB": 0x09, "SPACE": 0x20, "ESC": 0x1B,
    "ESCAPE": 0x1B, "BACKSPACE": 0x08, "UP": 0x26, "DOWN": 0x28, "LEFT": 0x25,
    "RIGHT": 0x27, "HOME": 0x24, "END": 0x23, "PAGEUP": 0x21, "PAGEDOWN": 0x22,
    "INSERT": 0x2D, "DELETE": 0x2E, "DEL": 0x2E,
    "SHIFT": 0x10, "CTRL": 0x11, "CONTROL": 0x11, "ALT": 0x12, "WIN": 0x5B,
    "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73, "F5": 0x74, "F6": 0x75,
    "F7": 0x76, "F8": 0x77, "F9": 0x78, "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
}
for _c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    VK[_c] = ord(_c)
for _d in "0123456789":
    VK[_d] = ord(_d)

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


_HANDLE = ctypes.c_void_p

for _name, _args, _ret in (
    ("EnumWindows", [WNDENUMPROC, wt.LPARAM], wt.BOOL),
    ("EnumChildWindows", [wt.HWND, WNDENUMPROC, wt.LPARAM], wt.BOOL),
    ("GetClassNameW", [wt.HWND, ctypes.c_wchar_p, ctypes.c_int], ctypes.c_int),
    ("GetWindowTextLengthW", [wt.HWND], ctypes.c_int),
    ("GetWindowTextW", [wt.HWND, ctypes.c_wchar_p, ctypes.c_int], ctypes.c_int),
    ("GetWindowThreadProcessId", [wt.HWND, ctypes.POINTER(wt.DWORD)], wt.DWORD),
    ("IsWindowVisible", [wt.HWND], wt.BOOL),
    ("IsWindow", [wt.HWND], wt.BOOL),
    ("GetForegroundWindow", [], wt.HWND),
    ("GetWindowRect", [wt.HWND, ctypes.POINTER(wt.RECT)], wt.BOOL),
    ("GetClientRect", [wt.HWND, ctypes.POINTER(wt.RECT)], wt.BOOL),
    ("ClientToScreen", [wt.HWND, ctypes.POINTER(wt.POINT)], wt.BOOL),
    ("MapWindowPoints", [wt.HWND, wt.HWND, ctypes.POINTER(wt.POINT), ctypes.c_uint], wt.BOOL),
    ("RealChildWindowFromPoint", [wt.HWND, wt.POINT], wt.HWND),
    ("PostMessageW", [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], wt.BOOL),
    ("SendMessageW", [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], wt.LPARAM),
    ("GetWindowDC", [wt.HWND], _HANDLE),
    ("ReleaseDC", [wt.HWND, _HANDLE], ctypes.c_int),
    ("PrintWindow", [wt.HWND, _HANDLE, wt.UINT], wt.BOOL),
    ("SetCursorPos", [ctypes.c_int, ctypes.c_int], wt.BOOL),
    ("SendInput", [wt.UINT, ctypes.POINTER(_INPUT), ctypes.c_int], wt.UINT),
    ("ShowWindow", [wt.HWND, ctypes.c_int], wt.BOOL),
    ("SetForegroundWindow", [wt.HWND], wt.BOOL),
    ("SetProcessDPIAware", [], wt.BOOL),
    ("SetFocus", [wt.HWND], wt.HWND),
):
    _func = getattr(user32, _name)
    _func.argtypes = _args
    _func.restype = _ret

for _name, _args, _ret in (
    ("CreateCompatibleDC", [_HANDLE], _HANDLE),
    ("CreateCompatibleBitmap", [_HANDLE, ctypes.c_int, ctypes.c_int], _HANDLE),
    ("SelectObject", [_HANDLE, _HANDLE], _HANDLE),
    ("DeleteObject", [_HANDLE], wt.BOOL),
    ("DeleteDC", [_HANDLE], wt.BOOL),
    ("GetDIBits", [_HANDLE, _HANDLE, wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_ubyte),
                   ctypes.POINTER(_BITMAPINFOHEADER), wt.UINT], ctypes.c_int),
):
    _func = getattr(gdi32, _name)
    _func.argtypes = _args
    _func.restype = _ret

kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = _HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [_HANDLE, wt.DWORD, ctypes.c_wchar_p,
                                                ctypes.POINTER(wt.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
kernel32.CloseHandle.argtypes = [_HANDLE]
kernel32.CloseHandle.restype = wt.BOOL


def _enable_dpi_awareness() -> str:
    """让本进程使用物理像素，与 UI Automation 的 BoundingRectangle 坐标一致。

    不做这一步时，GetWindowRect/ClientToScreen 返回 DPI 虚拟化坐标，
    而 PowerShell UIA 进程返回物理坐标，点击会命中错误位置。
    """
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)  # PER_MONITOR_AWARE
        return "per_monitor"
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
        return "system"
    except Exception:
        return "none"


DPI_AWARENESS = _enable_dpi_awareness()


# ---------------------------------------------------------------------------
# 图像编码（零依赖）
# ---------------------------------------------------------------------------
def _encode_png(width: int, height: int, rgb: bytes) -> bytes:
    stride = width * 3
    raw = bytearray((stride + 1) * height)
    src = memoryview(rgb)
    for y in range(height):
        off = y * stride
        dst = y * (stride + 1)
        raw[dst] = 0
        raw[dst + 1:dst + 1 + stride] = src[off:off + stride]
    comp = zlib.compress(bytes(raw), 6)

    def chunk(typ: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + typ + data
                + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", comp) + chunk(b"IEND", b""))


def _bgra_to_rgb(bits: bytes, width: int, height: int) -> bytes:
    """GDI 32bpp 是 bottom-up BGRA；先翻转行，再取 RGB。"""
    stride = width * 4
    if len(bits) < stride * height:
        raise CuError("CAPTURE_BUFFER_SHORT", "GDI 缓冲区长度不足")
    out = bytearray(width * height * 3)
    for y in range(height):
        src_row = height - 1 - y
        src_off = src_row * stride
        row = memoryview(bits)[src_off:src_off + stride]
        dst_off = y * width * 3
        out[dst_off:dst_off + width * 3:3] = bytes(row[2::4])
        out[dst_off + 1:dst_off + width * 3:3] = bytes(row[1::4])
        out[dst_off + 2:dst_off + width * 3:3] = bytes(row[0::4])
    return bytes(out)


class Win32Backend(Backend):
    name = "win32"
    environment = "host"
    focus_policy = "no_steal"

    def __init__(self, policy, context: dict | None = None):
        self.policy = policy
        self.context = context or {}
        self.isolated = bool(self.context.get("isolated_environment"))
        self.allow_foreground = bool(self.context.get("allow_foreground"))
        self.last_error = None

    # -- 能力声明 ----------------------------------------------------------
    def available(self) -> bool:
        return os.name == "nt"

    def capabilities(self) -> dict:
        native = lambda mode, note="": tool_capability(
            status=STATUS_NATIVE, mode=mode, requires_foreground=False,
            evidence="tools/desktop_api/native.py 复用 + K05 扩展", note=note)
        tools = {
            "screenshot": native("window_pw", "PrintWindow 窗口内截图"),
            "list_windows": native("enum"),
            "get_window": native("identity"),
            "launch_allowed_app": native("policy_template"),
            "click": tool_capability(status=STATUS_NATIVE, mode="bm_click/uia/postmessage",
                                    requires_foreground=False,
                                    evidence="tests/test_live_fixture.py",
                                    note="按钮优先 BM_CLICK；其余优先 UIA；最后窗口消息"),
            "double_click": tool_capability(status=STATUS_NATIVE, mode="postmessage",
                                           requires_foreground=False,
                                           evidence="无 live 断言",
                                           note="双击依赖控件处理 WM_LBUTTONDBLCLK"),
            "type_text": native("wm_char"),
            "press_key": native("wm_key"),
            "scroll": native("wm_mousewheel"),
            "wait_for": native("poll"),
            "read_ui_tree": native("uia_powershell"),
            "stop_execution": tool_capability(status=STATUS_NATIVE, mode="flag",
                                              evidence="session stop flag"),
        }
        if not self.available():
            for cap in tools.values():
                cap.update(status=STATUS_UNSUPPORTED, note="非 Windows 主机")
        return {"backend": self.name, "environment": self.environment,
                "focus_policy": self.focus_policy, "tools": tools}

    # -- 基础 --------------------------------------------------------------
    def _exe_of_pid(self, pid: int) -> str:
        if not pid:
            return ""
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ""
        try:
            size = wt.DWORD(260)
            buffer = ctypes.create_unicode_buffer(260)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return buffer.value
            return ""
        finally:
            kernel32.CloseHandle(handle)

    def _window_dict(self, hwnd: int) -> dict:
        length = user32.GetWindowTextLengthW(hwnd)
        title_buffer = ctypes.create_unicode_buffer(length + 2)
        if length > 0:
            user32.GetWindowTextW(hwnd, title_buffer, length + 2)
        class_buffer = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, class_buffer, 256)
        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        rect = wt.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        client = wt.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(client))
        origin = wt.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(origin))
        return {"hwnd": int(hwnd), "title": title_buffer.value.strip(),
                "class": class_buffer.value, "pid": int(pid.value),
                "exe": self._exe_of_pid(int(pid.value)),
                "rect": {"left": rect.left, "top": rect.top,
                         "width": max(0, rect.right - rect.left),
                         "height": max(0, rect.bottom - rect.top)},
                "client_rect": {"width": max(0, client.right - client.left),
                                "height": max(0, client.bottom - client.top)},
                "client_origin": {"x": origin.x, "y": origin.y},
                "visible": bool(user32.IsWindowVisible(hwnd)),
                "is_foreground": int(user32.GetForegroundWindow() or 0) == int(hwnd)}

    def list_windows(self, filter=None, only_allowed=False, **kwargs) -> list[dict]:
        windows = []

        @WNDENUMPROC
        def _callback(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                info = self._window_dict(hwnd)
                if not info["title"]:
                    return True
                if filter and str(filter).lower() not in info["title"].lower():
                    return True
                if only_allowed:
                    if self.policy.forbidden_reason(info["title"]):
                        return True
                    if self.policy.match_app(info) is None:
                        return True
                windows.append(info)
            except Exception:
                pass
            return True

        user32.EnumWindows(_callback, 0)
        windows.sort(key=lambda item: (not item["is_foreground"], item["pid"], item["hwnd"]))
        return windows

    def resolve(self, target=None) -> dict:
        if isinstance(target, dict) and target.get("hwnd"):
            hwnd = int(target["hwnd"])
            if not user32.IsWindow(hwnd):
                raise TargetError("WINDOW_CLOSED", "hwnd=%d 不存在" % hwnd)
            info = self._window_dict(hwnd)
            if target.get("title") and str(target["title"]).lower() not in info["title"].lower():
                raise TargetError("IDENTITY_MISMATCH", "标题不匹配")
            return info
        title = target if isinstance(target, str) else (target or {}).get("title")
        want_exe = (target or {}).get("exe") if isinstance(target, dict) else None
        if not title:
            raise TargetError("TARGET_REQUIRED", "必须提供 target（标题或 hwnd）")
        matches = [w for w in self.list_windows() if str(title).lower() in w["title"].lower()]
        if want_exe:
            matches = [w for w in matches
                       if Path(w.get("exe") or "").name.lower().startswith(str(want_exe).lower())]
        if not matches:
            raise TargetError("TARGET_NOT_FOUND", "找不到窗口 %r" % title)
        if len(matches) > 1:
            exact = [w for w in matches if w["title"] == title]
            if len(exact) != 1:
                raise TargetError("TARGET_AMBIGUOUS",
                                  "%r 匹配到 %d 个窗口" % (title, len(matches)),
                                  hwnds=[w["hwnd"] for w in matches])
            matches = exact
        return matches[0]

    def get_window(self, target, **kwargs) -> dict:
        info = self.resolve(target)
        rule = self.policy.match_app(info)
        forbidden = self.policy.forbidden_reason(info["title"])
        info["allowlisted"] = rule is not None and forbidden is None
        info["app_id"] = rule.app_id if rule else None
        info["workspace"] = rule.workspace if rule else None
        info["denied_reason"] = ("FORBIDDEN_TARGET:%s" % forbidden if forbidden
                                 else (None if rule else "NOT_ALLOWLISTED"))
        return info

    def validate(self, identity: dict) -> dict:
        hwnd = int(identity.get("hwnd") or 0)
        if not hwnd or not user32.IsWindow(hwnd):
            raise TargetError("WINDOW_CLOSED", "目标窗口已关闭", hwnd=hwnd)
        current = self._window_dict(hwnd)
        if identity.get("pid") and int(identity["pid"]) != current["pid"]:
            raise TargetError("IDENTITY_MISMATCH", "pid 变化", hwnd=hwnd)
        if identity.get("title") and identity["title"] != current["title"]:
            raise TargetError("IDENTITY_MISMATCH", "标题变化", hwnd=hwnd,
                              expected=identity["title"], actual=current["title"])
        return current

    # -- 截图 --------------------------------------------------------------
    def screenshot(self, target, *, save_path=None, max_width=1600, fmt="png",
                   screenshot_id=None, **kwargs) -> dict:
        info = self.resolve(target)
        identity = {"hwnd": info["hwnd"], "pid": info["pid"], "title": info["title"]}
        self.validate(identity)
        rect = wt.RECT()
        if not user32.GetWindowRect(info["hwnd"], ctypes.byref(rect)):
            raise CuError("CAPTURE_RECT_FAILED", "GetWindowRect 失败")
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if width <= 1 or height <= 1:
            raise CuError("CAPTURE_EMPTY_WINDOW", "窗口没有可截取区域")
        window_dc = user32.GetWindowDC(info["hwnd"])
        if not window_dc:
            raise CuError("CAPTURE_DC_FAILED", "GetWindowDC 失败")
        mem_dc = gdi32.CreateCompatibleDC(window_dc)
        bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
        old = gdi32.SelectObject(mem_dc, bitmap)
        try:
            ok = bool(user32.PrintWindow(info["hwnd"], mem_dc, PW_RENDERFULLCONTENT))
            header = _BITMAPINFOHEADER(biSize=40, biWidth=width, biHeight=height,
                                       biPlanes=1, biBitCount=32, biCompression=0,
                                       biSizeImage=width * height * 4)
            buffer = (ctypes.c_ubyte * (width * height * 4))()
            got = gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer,
                                  ctypes.byref(header), 0)
            if got == 0:
                raise CuError("CAPTURE_DIB_FAILED", "GetDIBits 失败")
            raw = bytes(buffer)
        finally:
            gdi32.SelectObject(mem_dc, old)
            gdi32.DeleteObject(bitmap)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(info["hwnd"], window_dc)
        if not ok:
            raise CuError("CAPTURE_PRINTWINDOW_FAILED", "PrintWindow 返回 0")

        scaled_w, scaled_h = width, height
        rgb = _bgra_to_rgb(raw, width, height)
        if max_width and width > int(max_width):
            scaled_w = int(max_width)
            scaled_h = max(1, int(height * scaled_w / width))
            rgb = _downscale_rgb(rgb, width, height, scaled_w, scaled_h)

        suffix = ".png" if fmt != "bmp" else ".bmp"
        path = Path(save_path) if save_path else Path(self.context.get(
            "screenshots_dir", ".")) / ("%s%s" % (screenshot_id or "shot", suffix))
        path.parent.mkdir(parents=True, exist_ok=True)
        if fmt == "bmp":
            flipped = _flip_rgb_to_bmp(rgb, scaled_w, scaled_h)
            file_header = struct.pack("<2sIHHI", b"BM", 14 + 40 + len(flipped), 0, 0, 54)
            info_header = struct.pack("<IiiHHIIiiII", 40, scaled_w, -scaled_h, 1, 32, 0,
                                      len(flipped), 0, 0, 0, 0)
            payload = file_header + info_header + flipped
        else:
            payload = _encode_png(scaled_w, scaled_h, rgb)
        path.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        self.validate(identity)
        return {"screenshot_id": screenshot_id, "path": str(path), "width": scaled_w,
                "height": scaled_h, "bytes": len(payload), "sha256": digest,
                "format": fmt, "native_size": [width, height],
                "method": "PrintWindow", "focus_stolen": False}

    # -- 命中测试与输入 ------------------------------------------------------
    def _hit(self, hwnd: int, x: int, y: int):
        """返回 (目标子窗口, 相对该窗口的客户区坐标)。"""
        point = wt.POINT(int(x), int(y))
        child = user32.RealChildWindowFromPoint(hwnd, point)
        if child and int(child) not in (0, hwnd):
            mapped = wt.POINT(int(x), int(y))
            user32.MapWindowPoints(hwnd, child, ctypes.byref(mapped), 1)
            return int(child), (mapped.x, mapped.y)
        return hwnd, (int(x), int(y))

    def _children(self, hwnd: int) -> list[dict]:
        result = []

        @WNDENUMPROC
        def _callback(child, _lparam):
            class_buffer = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(child, class_buffer, 256)
            length = user32.GetWindowTextLengthW(child)
            text_buffer = ctypes.create_unicode_buffer(length + 2)
            if length > 0:
                user32.GetWindowTextW(child, text_buffer, length + 2)
            rect = wt.RECT()
            user32.GetWindowRect(child, ctypes.byref(rect))
            result.append({"hwnd": int(child), "class": class_buffer.value,
                           "text": text_buffer.value,
                           "visible": bool(user32.IsWindowVisible(child)),
                           "rect": {"left": rect.left, "top": rect.top,
                                    "width": max(0, rect.right - rect.left),
                                    "height": max(0, rect.bottom - rect.top)}})
            return True

        user32.EnumChildWindows(hwnd, _callback, 0)
        return result

    def _mouse(self, hwnd: int, x: int, y: int, *, button="left", double=False,
               foreground=False) -> dict:
        child, (cx, cy) = self._hit(hwnd, x, y)
        down_map = {"left": (WM_LBUTTONDOWN, MK_LBUTTON),
                    "right": (WM_RBUTTONDOWN, MK_RBUTTON),
                    "middle": (WM_MBUTTONDOWN, MK_MBUTTON)}
        up_map = {"left": WM_LBUTTONUP, "right": WM_RBUTTONUP, "middle": WM_MBUTTONUP}
        down_msg, flags = down_map[button]
        lparam = (int(cy) << 16) | (int(cx) & 0xFFFF)
        if foreground:
            self._foreground_mouse(hwnd, x, y, button=button, double=double)
            return {"delivered": "sendinput", "child_hwnd": child,
                    "focus_stolen": True}
        if double:
            user32.PostMessageW(hwnd, WM_LBUTTONDBLCLK, flags, lparam)
        user32.PostMessageW(child, down_msg, flags, lparam)
        user32.PostMessageW(child, up_map[button], 0, lparam)
        if double:
            user32.PostMessageW(child, WM_LBUTTONDBLCLK, flags, lparam)
            user32.PostMessageW(child, WM_LBUTTONUP, 0, lparam)
        return {"delivered": "postmessage", "child_hwnd": child,
                "child_point": [cx, cy], "focus_stolen": False}

    def click(self, target, x, y, *, button="left", foreground=None, **kwargs) -> dict:
        info = self.resolve(target)
        identity = {"hwnd": info["hwnd"], "pid": info["pid"], "title": info["title"]}
        self.validate(identity)
        use_fg = self._foreground_allowed(foreground)
        if use_fg:
            result = self._mouse(info["hwnd"], int(x), int(y), button=button,
                                 foreground=True)
        else:
            result = None
            uia_reason = "no_supported_pattern"
            child, _child_point = self._hit(info["hwnd"], int(x), int(y))
            child_class = self._class_of(child)
            if button == "left" and "BUTTON" in child_class.upper():
                # 标准按钮/复选按钮：BM_CLICK 是控件消息，不移动光标、不抢焦点。
                if user32.PostMessageW(child, BM_CLICK, 0, 0):
                    result = {"ok": True, "pattern": "BM_CLICK", "child_hwnd": child,
                              "delivered": "bm_click", "focus_stolen": False}
            if not (result and result.get("ok")) and button == "left":
                # WinForms 的 Button 用真实光标位置判定命中，不读 lParam；
                # 因此优先用 UIA 模式（不移动光标、不抢焦点）。
                uia = self._uia_action(info["hwnd"], int(x), int(y), "invoke")
                if uia.get("ok"):
                    result = uia
                    result.update({"delivered": "uia_%s" % str(uia.get("pattern") or "invoke").lower(),
                                   "focus_stolen": False})
                else:
                    result = None
                    uia_reason = uia.get("reason")
            if not (result and result.get("ok")):
                fallback = self._mouse(info["hwnd"], int(x), int(y),
                                       button=button, foreground=False)
                fallback["delivery_uncertain"] = True
                fallback["uia_fallback_reason"] = uia_reason
                result = fallback
        self.validate(identity)
        result.update({"x": int(x), "y": int(y), "button": button,
                       "hwnd": info["hwnd"]})
        return result

    def _class_of(self, hwnd: int) -> str:
        try:
            return self._window_dict(hwnd).get("class", "")
        except Exception:
            return ""

    def _screen_point(self, hwnd: int, x: int, y: int) -> tuple[int, int]:
        child, (cx, cy) = self._hit(hwnd, x, y)
        point = wt.POINT(int(cx), int(cy))
        user32.ClientToScreen(child, ctypes.byref(point))
        return int(point.x), int(point.y)

    def _uia_action(self, hwnd: int, x: int, y: int, action: str) -> dict:
        script = Path(__file__).resolve().parents[2] / "fixtures" / "uia_action.ps1"
        if not script.is_file():
            return {"ok": False, "reason": "UIA_ACTION_HELPER_MISSING"}
        sx, sy = self._screen_point(hwnd, x, y)
        command = [_powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
                   "-File", str(script), "-ScreenX", str(sx), "-ScreenY", str(sy),
                   "-Action", action, "-Hwnd", str(hwnd)]
        try:
            completed = subprocess.run(command, capture_output=True, text=True,
                                       timeout=8.0, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            return {"ok": False, "reason": "UIA_ACTION_TIMEOUT"}
        try:
            document = json.loads(completed.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"ok": False, "reason": "UIA_ACTION_BAD_OUTPUT",
                    "stderr": (completed.stderr or "")[-200:]}
        document.setdefault("ok", False)
        document["screen_point"] = [sx, sy]
        return document

    def double_click(self, target, x, y, *, foreground=None, **kwargs) -> dict:
        info = self.resolve(target)
        identity = {"hwnd": info["hwnd"], "pid": info["pid"], "title": info["title"]}
        self.validate(identity)
        use_fg = self._foreground_allowed(foreground)
        result = self._mouse(info["hwnd"], int(x), int(y), double=True, foreground=use_fg)
        self.validate(identity)
        result.update({"x": int(x), "y": int(y), "hwnd": info["hwnd"]})
        return result

    def _foreground_allowed(self, requested) -> bool:
        if not requested:
            return False
        if not self.policy.front_input_enabled or not self.context.get("allow_foreground"):
            raise PolicyDenied("FOREGROUND_DISABLED",
                               "策略未开启前台输入（front_input.enabled=false）")
        if self.policy.require_isolated and not self.isolated:
            raise PolicyDenied("HOST_FOREGROUND_FORBIDDEN",
                               "前台合成输入只允许在已授权隔离客体中执行")
        return True

    def _foreground_key_combo(self, hwnd, parts, *, times=1):
        user32.SetForegroundWindow(hwnd)
        modifiers = [VK.get(part.upper()) for part in parts[:-1]]
        key = VK.get(parts[-1].upper()) or ord(parts[-1].upper())
        events = []
        for _ in range(max(1, int(times))):
            events.extend(_INPUT(type=INPUT_KEYBOARD,
                                 ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0))
                          for vk in modifiers)
            events.append(_INPUT(type=INPUT_KEYBOARD,
                                 ki=_KEYBDINPUT(wVk=key, wScan=0, dwFlags=0)))
            events.append(_INPUT(type=INPUT_KEYBOARD,
                                 ki=_KEYBDINPUT(wVk=key, wScan=0, dwFlags=KEYEVENTF_KEYUP)))
            events.extend(_INPUT(type=INPUT_KEYBOARD,
                                 ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP))
                          for vk in reversed(modifiers))
        array = (_INPUT * len(events))(*events)
        sent = user32.SendInput(len(events), array, ctypes.sizeof(_INPUT))
        if sent != len(events):
            raise CuError("SENDINPUT_FAILED", "SendInput 投递 %d/%d" % (sent, len(events)))

    def _foreground_mouse(self, hwnd, x, y, *, button="left", double=False):
        rect = wt.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        sx, sy = rect.left + int(x), rect.top + int(y)
        user32.SetCursorPos(sx, sy)
        events = []
        down = MOUSEEVENTF_LEFTDOWN if button == "left" else 0x0008
        up = MOUSEEVENTF_LEFTUP if button == "left" else 0x0010
        for _ in range(2 if double else 1):
            events.append(_INPUT(type=INPUT_MOUSE, mi=_MOUSEINPUT(dwFlags=down)))
            events.append(_INPUT(type=INPUT_MOUSE, mi=_MOUSEINPUT(dwFlags=up)))
        array = (_INPUT * len(events))(*events)
        sent = user32.SendInput(len(events), array, ctypes.sizeof(_INPUT))
        if sent != len(events):
            raise CuError("SENDINPUT_FAILED", "SendInput 投递 %d/%d" % (sent, len(events)))

    def _text_target(self, hwnd: int, control=None) -> tuple[int, str]:
        if control:
            return int(control), "explicit"
        for child in self._children(hwnd):
            cls = str(child["class"]).upper()
            if "EDIT" in cls or "TEXTBOX" in cls:
                return child["hwnd"], "auto_edit"
        return hwnd, "window_fallback"

    def type_text(self, target, text, *, replace=False, submit=False, control=None,
                  **kwargs) -> dict:
        info = self.resolve(target)
        identity = {"hwnd": info["hwnd"], "pid": info["pid"], "title": info["title"]}
        self.validate(identity)
        if not text:
            raise CuError("EMPTY_TEXT", "text 不能为空")
        target_hwnd, how = self._text_target(info["hwnd"], control)
        if str(TEXTBOX_PASSWORD_MARKER) in str(info.get("title") or ""):
            raise PolicyDenied("PASSWORD_FIELD", "拒绝向密码/登录窗口输入")
        if replace:
            self._clear_text(target_hwnd)
        sent = 0
        for char in str(text):
            code = 0x0D if char == "\n" else ord(char)
            if not user32.PostMessageW(target_hwnd, WM_CHAR, code, 0):
                raise CuError("INPUT_FAILED", "WM_CHAR 投递失败")
            sent += 1
            time.sleep(0.004)
        if submit:
            self._post_key(target_hwnd, "ENTER")
            self._post_key(info["hwnd"], "ENTER")
        self.validate(identity)
        return {"typed": sent, "target_hwnd": target_hwnd, "method": how,
                "submit": bool(submit), "focus_stolen": False}

    def _clear_text(self, hwnd: int) -> None:
        """replace 语义：用编辑控件消息精确清空，不依赖修饰键状态。

        PostMessage 无法建立 CTRL 按住状态，所以不用 Ctrl+A；EM_SETSEL + WM_CLEAR
        对标准 Edit/TextBox 可靠，失败再退回 WM_SETTEXT 清空。
        """
        try:
            user32.SendMessageW(hwnd, EM_SETSEL, 0, -1)
            user32.SendMessageW(hwnd, WM_CLEAR, 0, 0)
            return
        except Exception:
            pass
        user32.SendMessageW(hwnd, WM_SETTEXT, 0, "")

    def _post_key(self, hwnd: int, key: str) -> int:
        vk = VK.get(str(key).upper())
        if vk is None and len(str(key)) == 1:
            vk = ord(str(key).upper())
        if vk is None:
            raise CuError("UNSUPPORTED_KEY", "不支持的键: %r" % key)
        user32.PostMessageW(hwnd, WM_KEYDOWN, vk, 0)
        time.sleep(0.01)
        user32.PostMessageW(hwnd, WM_KEYUP, vk, 0)
        return vk

    def _post_key_combo(self, hwnd: int, parts: list[str]) -> list[int]:
        vks = [self._post_key(hwnd, part) for part in parts[:-1]] if len(parts) > 1 else []
        for part in parts[-1:]:
            vks.append(self._post_key(hwnd, part))
        return vks

    def press_key(self, target, key, *, times=1, **kwargs) -> dict:
        info = self.resolve(target)
        identity = {"hwnd": info["hwnd"], "pid": info["pid"], "title": info["title"]}
        self.validate(identity)
        parts = [part.strip() for part in str(key).replace(" ", "").split("+") if part.strip()]
        if not parts:
            raise CuError("UNSUPPORTED_KEY", "空按键")
        for part in parts:
            if part.upper() not in VK and len(part) != 1:
                raise CuError("UNSUPPORTED_KEY", "不支持的键: %r" % part)
        if len(parts) > 1:
            # PostMessage 不能建立修饰键按下状态；组合键必须前台 SendInput。
            if not self._foreground_allowed(kwargs.get("foreground")):
                raise PolicyDenied(
                    "COMBO_KEY_NEEDS_FOREGROUND",
                    "组合键 %s 需要前台输入；默认不抢焦点，故拒绝。"
                    "可改用单键或控件专属消息。" % "+".join(parts))
            self._foreground_key_combo(info["hwnd"], parts, times=int(times))
            self.validate(identity)
            return {"key": "+".join(parts), "times": int(times),
                    "delivered": "sendinput", "focus_stolen": True}
        vks = []
        for _ in range(max(1, min(50, int(times)))):
            vks.extend(self._post_key_combo(info["hwnd"], parts))
        self.validate(identity)
        return {"key": "+".join(parts), "times": int(times), "vk": vks,
                "focus_stolen": False}

    def scroll(self, target, x, y, delta, *, horizontal=False, **kwargs) -> dict:
        info = self.resolve(target)
        identity = {"hwnd": info["hwnd"], "pid": info["pid"], "title": info["title"]}
        self.validate(identity)
        child, (cx, cy) = self._hit(info["hwnd"], int(x), int(y))
        point = wt.POINT(int(cx), int(cy))
        user32.ClientToScreen(child, ctypes.byref(point))
        message = WM_MOUSEHWHEEL if horizontal else WM_MOUSEWHEEL
        wparam = (int(delta) & 0xFFFF) << 16
        lparam = ((point.y & 0xFFFF) << 16) | (point.x & 0xFFFF)
        if not user32.PostMessageW(child, message, wparam, lparam):
            raise CuError("INPUT_FAILED", "滚轮消息投递失败")
        self.validate(identity)
        return {"delta": int(delta), "horizontal": bool(horizontal),
                "target_hwnd": child, "focus_stolen": False}

    # -- UI 树 --------------------------------------------------------------
    def read_ui_tree(self, target, *, max_depth=4, max_nodes=200,
                     include_values=True, **kwargs) -> dict:
        info = self.resolve(target)
        script = Path(__file__).resolve().parents[2] / "fixtures" / "uia_tree.ps1"
        if not script.is_file():
            raise CuError("UIA_HELPER_MISSING", "缺少 %s" % script)
        exe = _powershell_exe()
        command = [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                   "-Hwnd", str(info["hwnd"]), "-MaxDepth", str(int(max_depth)),
                   "-MaxNodes", str(int(max_nodes)),
                   "-IncludeValues", "1" if include_values else "0"]
        started = time.monotonic()
        timeout = float(kwargs.get("timeout_seconds") or 15.0)
        try:
            completed = subprocess.run(command, capture_output=True, text=True,
                                       timeout=timeout, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            raise CuError("UIA_TIMEOUT", "UI Automation 读取超时（%.0fs）" % timeout)
        if completed.returncode != 0:
            raise CuError("UIA_FAILED", (completed.stderr or "")[-400:],
                          returncode=completed.returncode)
        try:
            document = json.loads(completed.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise CuError("UIA_BAD_OUTPUT", (completed.stdout or "")[-400:])
        document["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        document["hwnd"] = info["hwnd"]
        document["focus_stolen"] = False
        return document

    # -- 启动 --------------------------------------------------------------
    def launch(self, app_rule, arguments, *, token, evidence_dir, timeout_ms=8000,
               **kwargs) -> dict:
        launch = app_rule.launch or {}
        runner = str(launch.get("runner") or "powershell").lower()
        exe = str(launch.get("exe") or "")
        if not exe:
            raise PolicyDenied("APP_NOT_LAUNCHABLE", "app 未声明可启动")
        base = Path(__file__).resolve().parents[2]
        exe_path = Path(exe)
        if not exe_path.is_absolute():
            exe_path = base / exe_path
        if not exe_path.is_file():
            raise CuError("APP_BINARY_MISSING", "找不到可执行文件 %s" % exe_path)
        rendered = self.policy.expand_launch(app_rule, arguments, token=token,
                                             evidence_dir=str(evidence_dir))
        if runner == "powershell":
            command = [_powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
                       "-File", str(exe_path), *rendered]
        else:
            command = [str(exe_path), *rendered]
        creationflags = 0x08000000 if os.name == "nt" else 0
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, creationflags=creationflags)
        deadline = time.monotonic() + max(1.0, timeout_ms / 1000.0)
        hwnd = 0
        title = ""
        while time.monotonic() < deadline:
            if process.poll() is not None:
                stderr = (process.stderr.read() if process.stderr else "")[:300]
                raise CuError("APP_EXITED", "应用启动后立即退出: %s" % stderr)
            windows = self.list_windows()
            for window in windows:
                if window["pid"] == process.pid or (
                        app_rule.title_prefix
                        and window["title"].lower().startswith(app_rule.title_prefix.lower())):
                    hwnd, title = window["hwnd"], window["title"]
                    break
            if hwnd:
                break
            time.sleep(0.15)
        return {"app_id": app_rule.app_id, "pid": process.pid, "hwnd": hwnd,
                "title": title, "command": command[:2] + ["..."],
                "workspace": app_rule.workspace, "started": True}

    # -- 等待 --------------------------------------------------------------
    def wait_for(self, condition, *, target=None, value=None, timeout_ms=5000,
                 interval_ms=250, state_path=None, **kwargs) -> dict:
        deadline = time.monotonic() + max(0.1, timeout_ms / 1000.0)
        interval = max(0.05, interval_ms / 1000.0)
        started = time.monotonic()
        observed = None
        while time.monotonic() <= deadline:
            observed = self._probe_condition(condition, target, value, state_path)
            if observed.get("matched"):
                return {"condition": condition, "matched": True,
                        "waited_ms": int((time.monotonic() - started) * 1000),
                        "observed": observed}
            time.sleep(interval)
        return {"condition": condition, "matched": False,
                "timed_out": True, "timeout_ms": int(timeout_ms),
                "waited_ms": int((time.monotonic() - started) * 1000),
                "observed": observed}

    def _probe_condition(self, condition, target, value, state_path) -> dict:
        try:
            if condition == "window_exists":
                info = self.resolve(target)
                return {"matched": True, "hwnd": info["hwnd"], "title": info["title"]}
            if condition == "window_gone":
                try:
                    self.resolve(target)
                    return {"matched": False}
                except TargetError:
                    return {"matched": True}
            if condition == "title_contains":
                info = self.resolve(target)
                return {"matched": str(value or "").lower() in info["title"].lower(),
                        "title": info["title"]}
            if condition in ("ui_element", "text_visible"):
                tree = self.read_ui_tree(target, max_depth=5, max_nodes=400)
                needle = str(value or "").lower()
                found = []
                self._walk_tree(tree.get("root") or {}, needle, found)
                return {"matched": bool(found), "hits": found[:5]}
            if condition == "state_key":
                path = Path(state_path or (Path(self.context.get("evidence_dir", "."))
                                           / "state.json"))
                if not path.is_file():
                    return {"matched": False, "reason": "state_file_absent"}
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                key = str(value or "")
                return {"matched": key in data, "value": data.get(key)}
        except CuError as exc:
            return {"matched": False, "error": exc.to_dict()}
        return {"matched": False, "reason": "unknown_condition"}

    def _walk_tree(self, node, needle, found):
        if not isinstance(node, dict):
            return
        name = str(node.get("name") or "").lower()
        if needle and needle in name:
            found.append({"name": node.get("name"), "control_type": node.get("control_type"),
                          "depth": node.get("depth")})
        for child in node.get("children") or []:
            self._walk_tree(child, needle, found)

    # -- 停止 --------------------------------------------------------------
    def stop(self, **kwargs) -> dict:
        return {"backend_ack": True, "detail": "win32 后端无长驻动作；停止标志由会话层维护"}


TEXTBOX_PASSWORD_MARKER = "password"


def _powershell_exe() -> str:
    override = os.environ.get("AGENTHUB_POWERSHELL")
    if override:
        return override
    for candidate in ("powershell.exe", "pwsh.exe", "pwsh"):
        if candidate.lower().endswith(".exe"):
            return candidate
        path = shutil_which(candidate)
        if path:
            return path
    return "powershell.exe"


def shutil_which(name: str) -> str | None:
    from shutil import which
    return which(name)


def _flip_rgb_to_bmp(rgb: bytes, width: int, height: int) -> bytes:
    """RGB top-down -> BMP 需要的 32bpp BGRA bottom-up。"""
    row = width * 3
    out = bytearray(width * height * 4)
    for y in range(height):
        src_off = (height - 1 - y) * row
        dst_off = y * width * 4
        block = rgb[src_off:src_off + row]
        out[dst_off:dst_off + width * 4:4] = block[2::3]
        out[dst_off + 1:dst_off + width * 4:4] = block[1::3]
        out[dst_off + 2:dst_off + width * 4:4] = block[0::3]
        out[dst_off + 3:dst_off + width * 4:4] = b"\xff" * width
    return bytes(out)


def _downscale_rgb(rgb: bytes, width: int, height: int, tw: int, th: int) -> bytes:
    """最近邻缩放，保持确定性且无第三方依赖。"""
    out = bytearray(tw * th * 3)
    for y in range(th):
        sy = min(height - 1, int(y * height / th))
        src_row = sy * width * 3
        dst_row = y * tw * 3
        for x in range(tw):
            sx = min(width - 1, int(x * width / tw))
            off = src_row + sx * 3
            dst = dst_row + x * 3
            out[dst:dst + 3] = rgb[off:off + 3]
    return bytes(out)
