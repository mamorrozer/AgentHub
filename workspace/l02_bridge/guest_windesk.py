"""vm-desktop：真实 Windows 客体桌面适配层（只在 Guest 进程内运行）。

边界：
- 截图：VM 内抓客体自己的桌面（GetDC(NULL)）；宿主上只允许 PrintWindow
  指定白名单测试窗，绝不抓宿主整屏。
- 输入：默认 PostMessage / BM_CLICK / UIA Invoke，不移动系统光标、不抢焦点；
  只有 ``allow_sendinput`` 且确认在 VMware 客体里时，组合键才允许 SendInput。
- 只操作白名单窗口；非白名单窗口连 read_ui_tree 都拒绝。
- 不提供任意 shell、任意路径读写、任意 URL；应用启动只从白名单模板展开。

本模块不依赖第三方库，只用 ctypes + 标准库。UIA 走 Windows PowerShell
5.1 的 UIAutomationClient（uia_tree.ps1 / uia_action.ps1），随 Guest Agent
一起安装。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import time
import zlib
from pathlib import Path

IS_WINDOWS = os.name == "nt" and hasattr(ctypes, "windll")

_WORKSPACE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_K04_ROOT = os.environ.get("L02_K04_ROOT", _WORKSPACE)
if _K04_ROOT not in sys.path:
    sys.path.insert(0, _K04_ROOT)
try:
    from agenthub_ws import protocol as _P
except Exception:  # pragma: no cover - only when the SDK is unavailable
    _P = None

MAX_BODY = 8 * 1024 * 1024
ARG_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
WM_SETTEXT = 0x000C
WM_CLEAR = 0x0303
EM_SETSEL = 0x00B1
BM_CLICK = 0x00F5
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A
WM_MOUSEHWHEEL = 0x020E
MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002
MK_MBUTTON = 0x0010
PW_RENDERFULLCONTENT = 0x00000002

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DESKTOP_READOBJECTS = 0x0001
DESKTOP_SWITCHDESKTOP = 0x0100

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
ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


class DeskError(Exception):
    """vm-desktop 内部拒绝；映射为 K04 ProtocolError 的 400 响应。"""

    def __init__(self, code: str, message: str = ""):
        super().__init__("%s: %s" % (code, message) if message else code)
        self.code = code
        self.message = message


if _P is not None:
    class DeskError(_P.ProtocolError):  # type: ignore[misc,no-redef]
        """继承协议错误，让 Guest 的 dispatch 直接回 400 而不是 500。"""

        def __init__(self, code: str, message: str = ""):
            Exception.__init__(self, "%s: %s" % (code, message) if message else code)
            self.code = code
            self.message = message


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
WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def _bind(dll, name, restype, argtypes):
    fn = getattr(dll, name)
    fn.restype = restype
    fn.argtypes = argtypes
    return fn


_U = None
_G = None
_K = None
_PSAPI = None


def _ensure():
    global _U, _G, _K, _PSAPI
    if _U is not None:
        return _U, _G, _K, _PSAPI
    if not IS_WINDOWS:
        raise DeskError("E_NOT_WINDOWS", "vm-desktop requires Windows")
    u = ctypes.WinDLL("user32", use_last_error=True)
    g = ctypes.WinDLL("gdi32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)

    for name, args, ret in (
        ("EnumWindows", [WNDENUMPROC, wt.LPARAM], wt.BOOL),
        ("EnumChildWindows", [wt.HWND, WNDENUMPROC, wt.LPARAM], wt.BOOL),
        ("GetClassNameW", [wt.HWND, ctypes.c_wchar_p, ctypes.c_int], ctypes.c_int),
        ("GetWindowTextLengthW", [wt.HWND], ctypes.c_int),
        ("GetWindowTextW", [wt.HWND, ctypes.c_wchar_p, ctypes.c_int], ctypes.c_int),
        ("GetWindowThreadProcessId", [wt.HWND, ctypes.POINTER(wt.DWORD)], wt.DWORD),
        ("IsWindowVisible", [wt.HWND], wt.BOOL),
        ("IsWindow", [wt.HWND], wt.BOOL),
        ("GetForegroundWindow", [], wt.HWND),
        ("GetDesktopWindow", [], wt.HWND),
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
        ("GetSystemMetrics", [ctypes.c_int], ctypes.c_int),
        ("GetDpiForWindow", [wt.HWND], wt.UINT),
        ("SetProcessDpiAwarenessContext", [ctypes.c_void_p], wt.BOOL),
        ("OpenInputDesktop", [wt.DWORD, wt.BOOL, wt.DWORD], _HANDLE),
        ("CloseDesktop", [_HANDLE], wt.BOOL),
        ("SendInput", [wt.UINT, ctypes.POINTER(_INPUT), ctypes.c_int], wt.UINT),
        ("ShowWindow", [wt.HWND, ctypes.c_int], wt.BOOL),
        ("SetForegroundWindow", [wt.HWND], wt.BOOL),
        ("SetCursorPos", [ctypes.c_int, ctypes.c_int], wt.BOOL),
    ):
        _bind(u, name, ret, args)

    for name, args, ret in (
        ("CreateCompatibleDC", [_HANDLE], _HANDLE),
        ("CreateCompatibleBitmap", [_HANDLE, ctypes.c_int, ctypes.c_int], _HANDLE),
        ("SelectObject", [_HANDLE, _HANDLE], _HANDLE),
        ("DeleteObject", [_HANDLE], wt.BOOL),
        ("DeleteDC", [_HANDLE], wt.BOOL),
        ("GetDIBits", [_HANDLE, _HANDLE, wt.UINT, wt.UINT,
                       ctypes.POINTER(ctypes.c_ubyte),
                       ctypes.POINTER(_BITMAPINFOHEADER), wt.UINT], ctypes.c_int),
    ):
        _bind(g, name, ret, args)

    _bind(k, "OpenProcess", _HANDLE, [wt.DWORD, wt.BOOL, wt.DWORD])
    _bind(k, "QueryFullProcessImageNameW", wt.BOOL,
          [_HANDLE, wt.DWORD, ctypes.c_wchar_p, ctypes.POINTER(wt.DWORD)])
    _bind(k, "CloseHandle", wt.BOOL, [_HANDLE])
    _bind(k, "ProcessIdToSessionId", wt.BOOL, [wt.DWORD, ctypes.POINTER(wt.DWORD)])
    _bind(k, "GetTickCount64", ctypes.c_uint64, [])

    _bind(psapi, "EnumProcesses", wt.BOOL,
          [ctypes.POINTER(wt.DWORD), wt.DWORD, ctypes.POINTER(wt.DWORD)])

    _U, _G, _K, _PSAPI = u, g, k, psapi
    return u, g, k, psapi


try:
    if IS_WINDOWS:
        _ensure()
        # 与 UIA 的 BoundingRectangle 一致：物理像素
        _U["SetProcessDpiAwarenessContext"](ctypes.c_void_p(-4))
except Exception:
    pass


# ---------------------------------------------------------------------------
# 基础查询
# ---------------------------------------------------------------------------
def _wstr(hwnd, kind: str) -> str:
    u = _U
    if kind == "title":
        n = u["GetWindowTextLengthW"](hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 2)
        u["GetWindowTextW"](hwnd, buf, n + 2)
        return buf.value.strip()
    buf = ctypes.create_unicode_buffer(256)
    u["GetClassNameW"](hwnd, buf, 256)
    return buf.value


def _pid_of(hwnd: int) -> int:
    pid = wt.DWORD(0)
    _U["GetWindowThreadProcessId"](hwnd, ctypes.byref(pid))
    return int(pid.value)


def _exe_of_pid(pid: int) -> str:
    if not pid:
        return ""
    k = _K
    handle = k["OpenProcess"](PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        size = wt.DWORD(260)
        buffer = ctypes.create_unicode_buffer(260)
        if k["QueryFullProcessImageNameW"](handle, 0, buffer, ctypes.byref(size)):
            return buffer.value
        return ""
    finally:
        k["CloseHandle"](handle)


def machine_info() -> dict:
    info = {"os": sys.platform, "vendor": "", "product": "", "virtual": False,
            "hostname": os.environ.get("COMPUTERNAME", platform.node())}
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\BIOS") as key:
                for key_name, field in (("SystemManufacturer", "vendor"),
                                        ("SystemProductName", "product")):
                    try:
                        info[field] = str(winreg.QueryValueEx(key, key_name)[0])
                    except OSError:
                        pass
        except Exception:
            pass
        blob = ("%s %s" % (info["vendor"], info["product"])).lower()
        info["virtual"] = any(s in blob for s in
                              ("vmware", "virtual", "qemu", "kvm", "hyper-v"))
    return info


def screen_metrics() -> dict:
    u = _U
    w = int(u["GetSystemMetrics"](0))
    h = int(u["GetSystemMetrics"](1))
    dpi = 96
    try:
        dpi = int(u["GetDpiForWindow"](u["GetDesktopWindow"]())) or 96
    except Exception:
        pass
    return {"width": w, "height": h, "dpi": dpi, "monitors": int(u["GetSystemMetrics"](80)),
            "virtual": {"left": int(u["GetSystemMetrics"](76)),
                        "top": int(u["GetSystemMetrics"](77)),
                        "width": int(u["GetSystemMetrics"](78)),
                        "height": int(u["GetSystemMetrics"](79))}}


def session_info() -> dict:
    pid = os.getpid()
    sid = wt.DWORD(0)
    ok = _K["ProcessIdToSessionId"](pid, ctypes.byref(sid))
    locked = None
    try:
        handle = _U["OpenInputDesktop"](0, False, DESKTOP_READOBJECTS | DESKTOP_SWITCHDESKTOP)
        locked = not bool(handle)
        if handle:
            _U["CloseDesktop"](handle)
    except Exception:
        locked = None
    return {"pid": pid, "session_id": int(sid.value) if ok else None,
            "locked": locked, "user": os.environ.get("USERNAME", ""),
            "userdomain": os.environ.get("USERDOMAIN", "")}


def process_count() -> int:
    arr = (wt.DWORD * 2048)()
    needed = wt.DWORD(0)
    if not _PSAPI["EnumProcesses"](arr, ctypes.sizeof(arr), ctypes.byref(needed)):
        return 0
    return int(needed.value / ctypes.sizeof(wt.DWORD))


def encode_png(width: int, height: int, rgb: bytes) -> bytes:
    stride = width * 3
    if len(rgb) != stride * height:
        raise ValueError("rgb size mismatch")
    raw = bytearray((stride + 1) * height)
    src = memoryview(rgb)
    for y in range(height):
        off = y * stride
        dst = y * (stride + 1)
        raw[dst] = 0
        raw[dst + 1:dst + 1 + stride] = src[off:off + stride]
    comp = zlib.compress(bytes(raw), 6)

    def chunk(typ: bytes, data: bytes) -> bytes:
        return (struct_pack_len(data) + typ + data
                + struct_pack_len_crc(typ + data))

    ihdr = struct_pack_ihdr(width, height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", comp) + chunk(b"IEND", b"")


def struct_pack_len(data: bytes) -> bytes:
    import struct
    return struct.pack(">I", len(data))


def struct_pack_len_crc(data: bytes) -> bytes:
    import struct
    return struct.pack(">I", zlib.crc32(data) & 0xFFFFFFFF)


def struct_pack_ihdr(width: int, height: int) -> bytes:
    import struct
    return struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)


def bgra_to_rgb(bits: bytes, width: int, height: int, *, top_down: bool = False) -> bytes:
    stride = width * 4
    if len(bits) < stride * height:
        raise DeskError("E_CAPTURE_SHORT", "GDI buffer short")
    out = bytearray(width * height * 3)
    for y in range(height):
        src_row = y if top_down else (height - 1 - y)
        src_off = src_row * stride
        row = memoryview(bits)[src_off:src_off + stride]
        dst = y * width * 3
        out[dst:dst + width * 3:3] = bytes(row[2::4])
        out[dst + 1:dst + width * 3:3] = bytes(row[1::4])
        out[dst + 2:dst + width * 3:3] = bytes(row[0::4])
    return bytes(out)


def resize_rgb(rgb: bytes, width: int, height: int, tw: int, th: int) -> bytes:
    if tw == width and th == height:
        return rgb
    out = bytearray(tw * th * 3)
    for y in range(th):
        sy = int(y * height / th)
        row = sy * width * 3
        for x in range(tw):
            sx = int(x * width / tw)
            src = row + sx * 3
            dst = (y * tw + x) * 3
            out[dst:dst + 3] = rgb[src:src + 3]
    return bytes(out)


# ---------------------------------------------------------------------------
# 桌面
# ---------------------------------------------------------------------------
class WindowsDesktop:
    """真实 Windows 桌面模型。所有输入只落在白名单窗口内。"""

    mode = "vm-desktop"

    def __init__(self, apps: list[dict], *, capture: str = "auto",
                 allow_input: bool = True, allow_sendinput: bool = False,
                 uia_dir: str | None = None, audit=None, test_surface: str | None = None,
                 sandbox: str = "", install_dir: str = "", workspace: str = "l02"):
        if not IS_WINDOWS:
            raise DeskError("E_NOT_WINDOWS", "vm-desktop requires Windows")
        self.apps = {str(a.get("app_id")): dict(a) for a in apps}
        if not self.apps:
            raise DeskError("E_NO_APPS", "empty guest app allowlist")
        self.machine = machine_info()
        self.metrics = screen_metrics()
        self.width = int(self.metrics["width"])
        self.height = int(self.metrics["height"])
        self.sandbox = os.path.abspath(sandbox or os.getcwd())
        self.install_dir = os.path.abspath(install_dir or os.getcwd())
        self.workspace = workspace
        self.audit = audit or (lambda event, payload: None)
        self.allow_input = bool(allow_input)
        self.allow_sendinput = bool(allow_sendinput and self.machine["virtual"])
        self.uia_dir = os.path.abspath(uia_dir) if uia_dir else ""
        self.capture = self._resolve_capture(capture)
        self.test_surface = test_surface or self._default_surface()
        self._presses = 0
        self._checks = 0
        self._typed = ""
        self._keys: list[str] = []
        self._scrolls = 0
        self._double_clicks = 0
        self._clicks = 0
        self._launches: list[dict] = []
        if self.capture == "desktop" and not self.machine["virtual"]:
            raise DeskError("E_HOST_DESKTOP_FORBIDDEN",
                            "refuse full desktop capture outside a VM")
        if self.allow_sendinput and not self.machine["virtual"]:
            raise DeskError("E_HOST_SENDINPUT_FORBIDDEN",
                            "SendInput only inside an isolated VM")

    # -- setup ------------------------------------------------------------
    def _resolve_capture(self, requested: str) -> str:
        requested = str(requested or "auto").lower()
        if requested == "desktop":
            return "desktop"
        if requested == "window":
            return "window"
        return "desktop" if self.machine["virtual"] else "window"

    def _default_surface(self) -> str:
        for spec in self.apps.values():
            if spec.get("test_surface") or spec.get("app_id", "").endswith("_win"):
                return str(spec.get("title_prefix") or spec.get("title") or "")
        first = next(iter(self.apps.values()))
        return str(first.get("title_prefix") or first.get("title") or "")

    # -- window model -----------------------------------------------------
    def _window_dict(self, hwnd: int) -> dict:
        u = _U
        title = _wstr(hwnd, "title")
        klass = _wstr(hwnd, "class")
        pid = _pid_of(hwnd)
        rect = wt.RECT()
        u["GetWindowRect"](hwnd, ctypes.byref(rect))
        client = wt.RECT()
        u["GetClientRect"](hwnd, ctypes.byref(client))
        origin = wt.POINT(0, 0)
        u["ClientToScreen"](hwnd, ctypes.byref(origin))
        return {
            "hwnd": int(hwnd), "title": title, "class": klass, "pid": pid,
            "exe": _exe_of_pid(pid),
            "rect": {"left": rect.left, "top": rect.top,
                     "width": max(0, rect.right - rect.left),
                     "height": max(0, rect.bottom - rect.top)},
            "client_rect": {"width": max(0, client.right - client.left),
                            "height": max(0, client.bottom - client.top)},
            "client_origin": {"left": origin.x, "top": origin.y,
                              "x": origin.x, "y": origin.y},
            "visible": bool(u["IsWindowVisible"](hwnd)),
            "is_foreground": int(u["GetForegroundWindow"]() or 0) == int(hwnd),
        }

    def rule_for(self, window: dict) -> dict | None:
        title = str(window.get("title") or "").lower()
        klass = str(window.get("class") or "")
        for spec in self.apps.values():
            prefix = str(spec.get("title_prefix") or "").lower()
            exact = str(spec.get("title") or "").lower()
            class_prefix = str(spec.get("class_prefix") or "")
            if prefix and title.startswith(prefix):
                if not class_prefix or klass.startswith(class_prefix):
                    return spec
            if exact and title == exact:
                if not class_prefix or klass.startswith(class_prefix):
                    return spec
            glob = str(spec.get("title_glob") or "")
            if glob:
                import fnmatch
                if fnmatch.fnmatch(title, glob.lower()):
                    return spec
        return None

    def list_windows(self, filt: str | None = None, only_allowed: bool = False) -> list[dict]:
        u = _U
        found: list[dict] = []

        @WNDENUMPROC
        def _cb(hwnd, _lparam):
            try:
                if not u["IsWindowVisible"](hwnd):
                    return True
                info = self._window_dict(hwnd)
                if not info["title"]:
                    return True
                if filt and str(filt).lower() not in info["title"].lower():
                    return True
                rule = self.rule_for(info)
                info["allowlisted"] = rule is not None
                info["app_id"] = rule.get("app_id") if rule else None
                if only_allowed and not info["allowlisted"]:
                    return True
                found.append(info)
            except Exception:
                pass
            return True

        u["EnumWindows"](_cb, 0)
        found.sort(key=lambda item: (not item["is_foreground"], item["pid"], item["hwnd"]))
        return found

    def public_windows(self, filt: str | None = None) -> list[dict]:
        items = []
        for window in self.list_windows(filt):
            items.append({k: v for k, v in window.items()})
        return items

    def resolve(self, target) -> dict:
        if target is None or (isinstance(target, dict)
                              and not target.get("hwnd") and not target.get("title")):
            allowed = [w for w in self.list_windows() if w.get("allowlisted")]
            if len(allowed) == 1:
                return allowed[0]
            raise DeskError("E_TARGET_REQUIRED",
                            "target required (%d allowlisted windows)" % len(allowed))
        if isinstance(target, dict) and target.get("hwnd"):
            hwnd = int(target["hwnd"])
            if not _U["IsWindow"](hwnd):
                raise DeskError("E_TARGET_NOT_FOUND", "hwnd=%d closed" % hwnd)
            info = self._window_dict(hwnd)
            if target.get("title") and str(target["title"]).lower() not in info["title"].lower():
                raise DeskError("E_IDENTITY_MISMATCH", "title mismatch")
        else:
            title = target if isinstance(target, str) else (target or {}).get("title")
            if not title:
                raise DeskError("E_TARGET_REQUIRED", "target required")
            matches = [w for w in self.list_windows()
                       if str(title).lower() in str(w["title"]).lower()]
            if not matches:
                raise DeskError("E_TARGET_NOT_FOUND", "no window matching %r" % title)
            if len(matches) > 1:
                exact = [w for w in matches if w["title"] == title]
                if len(exact) != 1:
                    raise DeskError("E_TARGET_AMBIGUOUS",
                                    "%r matches %d windows" % (title, len(matches)))
                matches = exact
            info = matches[0]
        rule = self.rule_for(info)
        info["allowlisted"] = rule is not None
        info["app_id"] = rule.get("app_id") if rule else None
        if rule is None:
            raise DeskError("E_NOT_ALLOWLISTED", "window %r is not allowlisted" % info["title"])
        return info

    def wait_check(self, condition: str, target, value) -> tuple[bool, dict]:
        condition = str(condition)
        if condition == "window_exists":
            try:
                window = self.resolve(target)
                return True, {"hwnd": window["hwnd"], "title": window["title"]}
            except DeskError:
                return False, {"reason": "not_found"}
        if condition == "window_gone":
            try:
                self.resolve(target)
                return False, {"reason": "still_present"}
            except DeskError:
                return True, {"reason": "gone"}
        if condition == "title_contains":
            try:
                window = self.resolve(target)
            except DeskError:
                return False, {"reason": "not_found"}
            return (str(value or "").lower() in window["title"].lower(),
                    {"title": window["title"]})
        if condition in ("ui_element", "text_visible"):
            window = self.resolve(target)
            tree = self.read_tree(window)
            hits: list[str] = []

            def walk(node):
                if str(value or "").lower() in str(node.get("name") or "").lower():
                    hits.append(node.get("name"))
                for child in node.get("children") or []:
                    walk(child)

            walk(tree.get("root") or {})
            return bool(hits), {"hits": hits}
        if condition == "state_key":
            key = str(value or "")
            probe = self.probe()
            return key in probe, {"value": probe.get(key)}
        return False, {"reason": "unknown_condition"}

    # -- UIA ---------------------------------------------------------------
    def _powershell(self) -> str:
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        candidate = os.path.join(system_root, "System32", "WindowsPowerShell",
                                 "v1.0", "powershell.exe")
        return candidate if os.path.exists(candidate) else "powershell.exe"

    def _helper(self, name: str) -> str:
        for folder in (self.uia_dir, os.path.join(self.install_dir, "bin"),
                       str(Path(__file__).resolve().parents[1] / "deploy" / "fixtures")):
            if folder and os.path.isfile(os.path.join(folder, name)):
                return os.path.join(folder, name)
        raise DeskError("E_UIA_HELPER_MISSING", "missing %s" % name)

    def read_tree(self, window: dict, max_depth: int = 4, max_nodes: int = 200) -> dict:
        script = self._helper("uia_tree.ps1")
        cmd = [self._powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass",
               "-File", script, "-Hwnd", str(window["hwnd"]),
               "-MaxDepth", str(max(1, min(8, int(max_depth)))),
               "-MaxNodes", str(max(10, min(600, int(max_nodes)))),
               "-IncludeValues", "1"]
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=15,
                                  encoding="utf-8", errors="replace",
                                  creationflags=0x08000000)
        except subprocess.TimeoutExpired:
            raise DeskError("E_UIA_TIMEOUT", "UIA tree timed out")
        if done.returncode != 0:
            raise DeskError("E_UIA_FAILED", (done.stderr or done.stdout or "")[-300:])
        try:
            document = json.loads((done.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise DeskError("E_UIA_BAD_OUTPUT", (done.stdout or "")[-300:])
        document["hwnd"] = window["hwnd"]
        document["focus_stolen"] = False
        document["source"] = "windows-uia"
        return document

    def _uia_action(self, window: dict, x: int, y: int, action: str = "invoke") -> dict:
        script = self._helper("uia_action.ps1")
        origin = window.get("client_origin") or {}
        sx = int(origin.get("left", 0)) + int(x)
        sy = int(origin.get("top", 0)) + int(y)
        cmd = [self._powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass",
               "-File", script, "-Hwnd", str(window["hwnd"]),
               "-ScreenX", str(sx), "-ScreenY", str(sy), "-Action", action]
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=10,
                                  encoding="utf-8", errors="replace",
                                  creationflags=0x08000000)
        except subprocess.TimeoutExpired:
            return {"ok": False, "reason": "UIA_ACTION_TIMEOUT"}
        try:
            document = json.loads((done.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"ok": False, "reason": "UIA_ACTION_BAD_OUTPUT"}
        document.setdefault("ok", False)
        document["screen_point"] = [sx, sy]
        return document

    # -- input ------------------------------------------------------------
    def _require_input(self) -> None:
        if not self.allow_input:
            raise DeskError("E_INPUT_DISABLED", "guest input switch is off")

    def _hit(self, hwnd: int, x: int, y: int) -> tuple[int, tuple[int, int]]:
        point = wt.POINT(int(x), int(y))
        child = _U["RealChildWindowFromPoint"](hwnd, point)
        if child and int(child) not in (0, int(hwnd)):
            mapped = wt.POINT(int(x), int(y))
            _U["MapWindowPoints"](hwnd, child, ctypes.byref(mapped), 1)
            return int(child), (int(mapped.x), int(mapped.y))
        return int(hwnd), (int(x), int(y))

    def _post_mouse(self, child: int, cx: int, cy: int, down: int, up: int,
                    flags: int = 0, double: bool = False) -> None:
        lparam = (int(cy) << 16) | (int(cx) & 0xFFFF)
        if double:
            _U["PostMessageW"](child, WM_LBUTTONDBLCLK, flags, lparam)
        _U["PostMessageW"](child, down, flags, lparam)
        _U["PostMessageW"](child, up, 0, lparam)
        if double:
            _U["PostMessageW"](child, WM_LBUTTONDBLCLK, flags, lparam)
            _U["PostMessageW"](child, WM_LBUTTONUP, 0, lparam)

    def apply_click(self, window: dict, x: int, y: int, button: str = "left") -> dict:
        self._require_input()
        self._clicks += 1
        child, (cx, cy) = self._hit(window["hwnd"], x, y)
        klass = _wstr(child, "class")
        delivered = None
        if button == "left" and ("BUTTON" in klass.upper() or "CHECKBOX" in klass.upper()):
            if _U["PostMessageW"](child, BM_CLICK, 0, 0):
                delivered = "bm_click"
                if "CHECK" in klass.upper():
                    self._checks = 0 if self._checks else 1
                else:
                    self._presses += 1
        if delivered is None and button == "left":
            uia = self._uia_action(window, x, y, "invoke")
            if uia.get("ok"):
                delivered = "uia_%s" % str(uia.get("pattern") or "invoke").lower()
                self._presses += 1
        if delivered is None:
            down = {"left": WM_LBUTTONDOWN, "right": WM_RBUTTONDOWN,
                    "middle": WM_MBUTTONDOWN}.get(button, WM_LBUTTONDOWN)
            up = {"left": WM_LBUTTONUP, "right": WM_RBUTTONUP,
                  "middle": WM_MBUTTONUP}.get(button, WM_LBUTTONUP)
            flags = {"left": MK_LBUTTON, "right": MK_RBUTTON,
                     "middle": MK_MBUTTON}.get(button, MK_LBUTTON)
            self._post_mouse(child, cx, cy, down, up, flags)
            delivered = "postmessage"
        effect = {
            "hit": ("button" if "BUTTON" in klass.upper()
                    else "checkbox" if "CHECKBOX" in klass.upper()
                    else "control" if child != window["hwnd"] else "window"),
            "delivered": delivered,
            "child_class": klass,
            "client": {"x": int(x), "y": int(y)},
            "focus_stolen": False,
            "presses": self._presses,
            "checks": self._checks,
        }
        return self._with_app_state(window, effect)

    def apply_double_click(self, window: dict, x: int, y: int) -> dict:
        self._require_input()
        self._double_clicks += 1
        child, (cx, cy) = self._hit(window["hwnd"], x, y)
        self._post_mouse(child, cx, cy, WM_LBUTTONDOWN, WM_LBUTTONUP,
                         MK_LBUTTON, double=True)
        effect = {"hit": "control" if child != window["hwnd"] else "window",
                  "delivered": "postmessage_dblclick",
                  "double_clicks": self._double_clicks,
                  "focus_stolen": False}
        return self._with_app_state(window, effect)

    def _text_target(self, hwnd: int) -> int:
        target = [hwnd]
        u = _U

        @WNDENUMPROC
        def _cb(child, _lparam):
            cls = _wstr(child, "class").upper()
            if "EDIT" in cls or "TEXTBOX" in cls:
                target[0] = int(child)
                return False
            return True

        u["EnumChildWindows"](hwnd, _cb, 0)
        return target[0]

    def apply_type(self, text: str, replace: bool = False, submit: bool = False,
                   window: dict | None = None) -> dict:
        self._require_input()
        if window is None:
            raise DeskError("E_TARGET_REQUIRED", "type_text needs a window")
        target = self._text_target(window["hwnd"])
        if replace:
            try:
                _U["SendMessageW"](target, EM_SETSEL, 0, -1)
                _U["SendMessageW"](target, WM_CLEAR, 0, 0)
            except Exception:
                _U["SendMessageW"](target, WM_SETTEXT, 0, "")
        sent = 0
        for char in str(text):
            code = 0x0D if char == "\n" else ord(char)
            if not _U["PostMessageW"](target, WM_CHAR, code, 1):
                raise DeskError("E_INPUT_FAILED", "WM_CHAR failed")
            sent += 1
            time.sleep(0.004)
        if submit:
            self._post_key(target, "ENTER")
            self._post_key(window["hwnd"], "ENTER")
        self._typed = (("" if replace else self._typed) + str(text))[:4000]
        effect = {"typed": sent, "typed_chars": sent, "target_hwnd": target,
                  "delivery": "wm_char", "focus_stolen": False,
                  "submit": bool(submit)}
        return self._with_app_state(window, effect)

    def _post_key(self, hwnd: int, key: str) -> int:
        vk = VK.get(str(key).upper())
        if vk is None and len(str(key)) == 1:
            vk = ord(str(key).upper())
        if vk is None:
            raise DeskError("E_UNSUPPORTED_KEY", "unsupported key %r" % key)
        _U["PostMessageW"](hwnd, WM_KEYDOWN, vk, 0)
        time.sleep(0.01)
        _U["PostMessageW"](hwnd, WM_KEYUP, vk, 0)
        return vk

    def _sendinput_key_combo(self, window: dict, parts: list[str], times: int) -> None:
        if not self.allow_sendinput:
            raise DeskError("E_COMBO_NEEDS_FOREGROUND",
                            "key combo needs SendInput; enable --allow-sendinput in a VM")
        _U["SetForegroundWindow"](window["hwnd"])
        modifiers = [VK.get(part.upper()) for part in parts[:-1]]
        key = VK.get(parts[-1].upper()) or ord(parts[-1].upper())
        events = []
        for _ in range(max(1, min(50, int(times)))):
            for vk in modifiers:
                events.append(_INPUT(type=INPUT_KEYBOARD,
                                     ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0)))
            events.append(_INPUT(type=INPUT_KEYBOARD,
                                 ki=_KEYBDINPUT(wVk=key, wScan=0, dwFlags=0)))
            events.append(_INPUT(type=INPUT_KEYBOARD,
                                 ki=_KEYBDINPUT(wVk=key, wScan=0,
                                                dwFlags=KEYEVENTF_KEYUP)))
            for vk in reversed(modifiers):
                events.append(_INPUT(type=INPUT_KEYBOARD,
                                     ki=_KEYBDINPUT(wVk=vk, wScan=0,
                                                    dwFlags=KEYEVENTF_KEYUP)))
        array = (_INPUT * len(events))(*events)
        sent = _U["SendInput"](len(events), array, ctypes.sizeof(_INPUT))
        if sent != len(events):
            raise DeskError("E_SENDINPUT_FAILED", "SendInput %d/%d" % (sent, len(events)))

    def apply_key(self, key: str, times: int = 1, window: dict | None = None) -> dict:
        self._require_input()
        if window is None:
            raise DeskError("E_TARGET_REQUIRED", "press_key needs a window")
        parts = [p.strip() for p in str(key).replace(" ", "").split("+") if p.strip()]
        if not parts:
            raise DeskError("E_UNSUPPORTED_KEY", "empty key")
        for part in parts:
            if part.upper() not in VK and len(part) != 1:
                raise DeskError("E_UNSUPPORTED_KEY", "unsupported key %r" % part)
        if len(parts) > 1:
            self._sendinput_key_combo(window, parts, int(times))
            delivered = "sendinput"
            focus_stolen = True
        else:
            vks = []
            for _ in range(max(1, min(50, int(times)))):
                vks.append(self._post_key(window["hwnd"], parts[0]))
            delivered = "wm_key"
            focus_stolen = False
        for _ in range(max(1, min(50, int(times)))):
            self._keys.append("+".join(parts).upper())
        effect = {"key": "+".join(parts), "times": int(times), "delivery": delivered,
                  "keys": len(self._keys), "focus_stolen": focus_stolen}
        return self._with_app_state(window, effect)

    def apply_scroll(self, window: dict, x: int, y: int, delta: int,
                     horizontal: bool = False) -> dict:
        self._require_input()
        self._scrolls += 1
        child, (cx, cy) = self._hit(window["hwnd"], x, y)
        point = wt.POINT(int(cx), int(cy))
        _U["ClientToScreen"](child, ctypes.byref(point))
        message = WM_MOUSEHWHEEL if horizontal else WM_MOUSEWHEEL
        wparam = (int(delta) & 0xFFFF) << 16
        lparam = ((point.y & 0xFFFF) << 16) | (point.x & 0xFFFF)
        if not _U["PostMessageW"](child, message, wparam, lparam):
            raise DeskError("E_INPUT_FAILED", "wheel failed")
        effect = {"delta": int(delta), "horizontal": bool(horizontal),
                  "scrolls": self._scrolls, "focus_stolen": False}
        return self._with_app_state(window, effect)

    # -- app launch ------------------------------------------------------
    def launch(self, app_id: str, arguments: list[str]) -> dict:
        self._require_input()
        spec = self.apps.get(app_id)
        if not spec:
            raise DeskError("E_APP_NOT_ALLOWED", "app_id %r not allowlisted" % app_id)
        if len(arguments) > 4:
            raise DeskError("E_BAD_ARGUMENT", "too many arguments")
        for value in arguments:
            if not ARG_RE.match(str(value)):
                raise DeskError("E_BAD_ARGUMENT", "argument rejected %r" % value)
        launch = spec.get("launch") or {}
        runner = str(launch.get("runner") or "powershell").lower()
        template = [str(x).format(sandbox=self.sandbox, install=self.install_dir,
                                  workspace=self.workspace,
                                  app_id=app_id,
                                  token=self._launch_token()) for x in
                    (launch.get("args") or [])]
        target = str(launch.get("exe") or "").format(
            sandbox=self.sandbox, install=self.install_dir, workspace=self.workspace)
        if not target:
            raise DeskError("E_APP_NOT_LAUNCHABLE", "app has no launch.exe")
        if not os.path.isabs(target):
            target = os.path.join(self.install_dir, target)
        if not os.path.isfile(target):
            raise DeskError("E_APP_BINARY_MISSING", "missing %s" % target)
        if runner == "powershell":
            cmd = [self._powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass",
                   "-WindowStyle", "Hidden", "-File", target, *template, *arguments]
        else:
            cmd = [target, *template, *arguments]
        creationflags = 0x08000000 if IS_WINDOWS else 0
        try:
            proc = subprocess.Popen(cmd, cwd=self.install_dir,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, creationflags=creationflags)
        except OSError as exc:
            raise DeskError("E_APP_LAUNCH_FAILED", str(exc)[:160])
        prefix = str(spec.get("title_prefix") or "").lower()
        deadline = time.monotonic() + 10.0
        window = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                err = ""
                try:
                    err = (proc.stderr.read() or "")[-300:]
                except Exception:
                    pass
                raise DeskError("E_APP_EXITED", "app exited: %s" % err)
            for item in self.list_windows():
                if item["pid"] == proc.pid:
                    window = item
                    break
                if prefix and item["title"].lower().startswith(prefix):
                    window = item
                    break
            if window:
                break
            time.sleep(0.2)
        record = {"app_id": app_id, "pid": proc.pid,
                  "hwnd": window["hwnd"] if window else None,
                  "title": window["title"] if window else "",
                  "created": window is not None, "arguments": template + list(arguments),
                  "executed_in": "guest", "profile": "windows-desktop"}
        self._launches.append(record)
        return record

    def _launch_token(self) -> str:
        return str(getattr(self, "_token", "l02"))[:32]

    def set_task_token(self, token: str) -> None:
        self._token = token

    def _with_app_state(self, window: dict, effect: dict) -> dict:
        rule = self.rule_for(window)
        app_id = rule.get("app_id") if rule else None
        spec = self.apps.get(app_id or "", {})
        state_file = spec.get("state_file")
        if state_file:
            path = str(state_file).format(sandbox=self.sandbox, install=self.install_dir,
                                          workspace=self.workspace, app_id=app_id or "")
            try:
                if os.path.isfile(path):
                    effect["app_state"] = json.loads(open(path, "r", encoding="utf-8").read())
            except (OSError, ValueError):
                pass
        if app_id:
            effect["app_id"] = app_id
        return effect

    # -- capture ---------------------------------------------------------
    def _capture_window_png(self, window: dict, max_width: int) -> tuple[bytes, int, int]:
        u, g = _U, _G
        rect = wt.RECT()
        if not u["GetWindowRect"](window["hwnd"], ctypes.byref(rect)):
            raise DeskError("E_CAPTURE_RECT_FAILED", "GetWindowRect failed")
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if width <= 1 or height <= 1:
            raise DeskError("E_CAPTURE_EMPTY", "empty window")
        window_dc = u["GetWindowDC"](window["hwnd"])
        if not window_dc:
            raise DeskError("E_CAPTURE_DC_FAILED", "GetWindowDC failed")
        mem = g["CreateCompatibleDC"](window_dc)
        bmp = _HANDLE()
        old = None
        try:
            bmp = g["CreateCompatibleBitmap"](window_dc, width, height)
            old = g["SelectObject"](mem, bmp)
            ok = bool(u["PrintWindow"](window["hwnd"], mem, PW_RENDERFULLCONTENT))
            header = _BITMAPINFOHEADER(biSize=40, biWidth=width, biHeight=height,
                                       biPlanes=1, biBitCount=32, biCompression=0,
                                       biSizeImage=width * height * 4)
            buf = (ctypes.c_ubyte * (width * height * 4))()
            got = g["GetDIBits"](mem, bmp, 0, height, buf, ctypes.byref(header), 0)
            if not ok:
                raise DeskError("E_CAPTURE_PRINTWINDOW_FAILED", "PrintWindow returned 0")
            if not got:
                raise DeskError("E_CAPTURE_DIB_FAILED", "GetDIBits failed")
            rgb = bgra_to_rgb(bytes(buf), width, height, top_down=False)
        finally:
            if old:
                g["SelectObject"](mem, old)
            if bmp:
                g["DeleteObject"](bmp)
            g["DeleteDC"](mem)
            u["ReleaseDC"](window["hwnd"], window_dc)
        tw, th = width, height
        if max_width and width > int(max_width):
            tw = int(max_width)
            th = max(1, int(height * tw / width))
            rgb = resize_rgb(rgb, width, height, tw, th)
        return encode_png(tw, th, rgb), tw, th

    def render(self, max_width: int = 1280) -> tuple[bytes, int, int, dict]:
        if self.capture == "desktop":
            if not self.machine["virtual"]:
                raise DeskError("E_HOST_DESKTOP_FORBIDDEN", "host desktop capture refused")
            from agenthub_ws.guest_agent.canvas import capture_screen_png
            png, width, height = capture_screen_png(int(max_width or 1280))
            return png, width, height, {
                "source": "guest-gdi-desktop", "capture_target": "desktop",
                "guest_desktop_captured": True, "host_desktop_captured": False,
                "virtual_machine": True, "dpi": self.metrics.get("dpi"),
            }
        surface = self._surface_window()
        png, width, height = self._capture_window_png(surface, int(max_width or 1280))
        return png, width, height, {
            "source": "guest-gdi-window", "capture_target": "window",
            "guest_desktop_captured": False, "host_desktop_captured": False,
            "rehearsal": True, "virtual_machine": bool(self.machine["virtual"]),
            "window_title": surface["title"], "window_hwnd": surface["hwnd"],
        }

    def _surface_window(self) -> dict:
        candidates = [w for w in self.list_windows()
                      if str(w["title"]).lower().startswith(str(self.test_surface).lower())]
        if not candidates:
            raise DeskError("E_TEST_SURFACE_NOT_FOUND",
                            "test surface %r not found" % self.test_surface)
        return candidates[0]

    # -- probe -----------------------------------------------------------
    def probe(self) -> dict:
        try:
            screenshot_meta = {"capture": self.capture}
        except Exception:
            screenshot_meta = {}
        return {
            "display": "vm-desktop",
            "capture": self.capture,
            "capture_target": "desktop" if self.capture == "desktop" else "window",
            "virtual_machine": bool(self.machine["virtual"]),
            "vendor": self.machine.get("vendor"),
            "product": self.machine.get("product"),
            "hostname": self.machine.get("hostname"),
            "screen": [self.width, self.height],
            "dpi": self.metrics.get("dpi"),
            "monitors": self.metrics.get("monitors"),
            "session": session_info(),
            "processes": process_count(),
            "windows": len([w for w in self.list_windows() if w["title"]]),
            "allowlisted_windows": len([w for w in self.list_windows() if w.get("allowlisted")]),
            "uia": os.path.isfile(os.path.join(self.uia_dir or self.install_dir,
                                               "uia_tree.ps1")),
            "input": {"enabled": self.allow_input, "mode": "postmessage+uia",
                      "sendinput": self.allow_sendinput},
            "launches": self._launches[-3:],
            "screenshot": screenshot_meta,
        }

    @property
    def state(self) -> dict:
        return {"_display": "vm-desktop", "_task": getattr(self, "_token", ""),
                "_stop": "running", "_scopes": 0, "_log": []}
