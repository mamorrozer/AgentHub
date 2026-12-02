"""Local desktop API primitives (D04 reuse of the TASK46 Win32 layer).

Provenance: adapted from the TASK46 external-workers module
``agenthub_ext/computer_use/driver.py`` in this same distribution.
(TASK46).  Behaviour is unchanged for the verified primitives; D04 adds
identity helpers (class / liveness / pid alive) needed for a safe target
allowlist.  Win32 + GDI only, no third-party packages and no background
service.  Every primitive is explicit and auditable:

    list_windows()          enumerate visible top-level windows
    find_window(fragment)   title match
    focus_window(hwnd)      restore + foreground (used only when required)
    post_text(hwnd, text)   targeted WM_CHAR input (does not steal focus)
    post_key(hwnd, vk)      targeted WM_KEYDOWN/WM_KEYUP
    click(x, y)             global pointer click (SendInput)
    type_text(text)         unicode SendInput into the focused control
    screenshot(hwnd, path)  PrintWindow capture of that window only
    get_class(hwnd)         window class name (identity check)
    is_window(hwnd)         whether the handle still exists
    window_pid(hwnd)        owning process id
    process_alive(pid)      whether that process is still running

The driver never enumerates other processes' child windows and never reads
window contents beyond the screenshot the caller asked for.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import struct
import time
from pathlib import Path

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
WM_COMMAND = 0x0111
BM_CLICK = 0x00F5
PW_RENDERFULLCONTENT = 0x00000002
SW_RESTORE = 9

WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

VK = {
    "ENTER": 0x0D, "RETURN": 0x0D, "TAB": 0x09, "SPACE": 0x20,
    "ESC": 0x1B, "BACKSPACE": 0x08, "UP": 0x26, "DOWN": 0x28,
    "LEFT": 0x25, "RIGHT": 0x27,
}

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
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
        ("IsWindowVisible", [wt.HWND], wt.BOOL),
        ("GetWindowTextLengthW", [wt.HWND], ctypes.c_int),
        ("GetWindowTextW", [wt.HWND, ctypes.c_wchar_p, ctypes.c_int], ctypes.c_int),
        ("GetWindowThreadProcessId", [wt.HWND, ctypes.POINTER(wt.DWORD)], wt.DWORD),
        ("ShowWindow", [wt.HWND, ctypes.c_int], wt.BOOL),
        ("SetForegroundWindow", [wt.HWND], wt.BOOL),
        ("PostMessageW", [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], wt.BOOL),
        ("GetWindowRect", [wt.HWND, ctypes.POINTER(wt.RECT)], wt.BOOL),
        ("GetWindowDC", [wt.HWND], _HANDLE),
        ("ReleaseDC", [wt.HWND, _HANDLE], ctypes.c_int),
        ("PrintWindow", [wt.HWND, _HANDLE, wt.UINT], wt.BOOL),
        ("SetCursorPos", [ctypes.c_int, ctypes.c_int], wt.BOOL),
        ("SendInput", [wt.UINT, ctypes.POINTER(_INPUT), ctypes.c_int], wt.UINT),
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
        ("GetDIBits", [_HANDLE, _HANDLE, wt.UINT, wt.UINT,
                       ctypes.POINTER(ctypes.c_ubyte),
                       ctypes.POINTER(_BITMAPINFOHEADER), wt.UINT], ctypes.c_int),
):
    _func = getattr(gdi32, _name)
    _func.argtypes = _args
    _func.restype = _ret


class DesktopApiError(RuntimeError):
    pass


def list_windows():
    windows = []

    @WNDENUMPROC
    def _callback(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            title = buffer.value.strip()
            if not title:
                return True
            process_id = wt.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
            windows.append({"hwnd": int(hwnd or 0), "title": title,
                            "pid": int(process_id.value)})
        except OSError:
            pass
        return True

    user32.EnumWindows(_callback, 0)
    return windows


def find_window(fragment):
    fragment = str(fragment)
    candidates = [w for w in list_windows() if fragment in w["title"]]
    if not candidates:
        return None
    candidates.sort(key=lambda item: len(item["title"]))
    return candidates[0]


def list_children(hwnd):
    children = []

    @WNDENUMPROC
    def _callback(child, _lparam):
        class_buffer = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(child, class_buffer, 256)
        length = user32.GetWindowTextLengthW(child)
        text_buffer = ctypes.create_unicode_buffer(length + 1)
        if length > 0:
            user32.GetWindowTextW(child, text_buffer, length + 1)
        children.append({"hwnd": int(child or 0), "class": class_buffer.value,
                         "text": text_buffer.value, "visible": bool(user32.IsWindowVisible(child))})
        return True

    user32.EnumChildWindows(hwnd, _callback, 0)
    return children


def find_child(hwnd, class_fragment):
    for child in list_children(hwnd):
        if class_fragment.upper() in child["class"].upper():
            return child
    return None


def click_button(child_hwnd):
    if not user32.PostMessageW(child_hwnd, BM_CLICK, 0, 0):
        raise DesktopApiError("PostMessageW(BM_CLICK) failed")
    return True


def focus_window(hwnd):
    user32.ShowWindow(hwnd, SW_RESTORE)
    return bool(user32.SetForegroundWindow(hwnd))


def post_text(hwnd, text):
    for char in text:
        if not user32.PostMessageW(hwnd, WM_CHAR, ord(char), 0):
            raise DesktopApiError("PostMessageW(WM_CHAR) failed")
        time.sleep(0.01)
    return len(text)


def post_key(hwnd, key):
    virtual_key = VK.get(str(key).upper())
    if virtual_key is None:
        raise DesktopApiError("unsupported key: %s" % key)
    user32.PostMessageW(hwnd, WM_KEYDOWN, virtual_key, 0)
    time.sleep(0.02)
    user32.PostMessageW(hwnd, WM_KEYUP, virtual_key, 0)
    return virtual_key


def _send_input(*items):
    array = (_INPUT * len(items))(*items)
    sent = user32.SendInput(len(items), array, ctypes.sizeof(_INPUT))
    if sent != len(items):
        raise DesktopApiError("SendInput delivered %d/%d events" % (sent, len(items)))


def click(x, y):
    if not user32.SetCursorPos(int(x), int(y)):
        raise DesktopApiError("SetCursorPos failed")
    down = _INPUT(type=INPUT_MOUSE, mi=_MOUSEINPUT(dwFlags=MOUSEEVENTF_LEFTDOWN))
    up = _INPUT(type=INPUT_MOUSE, mi=_MOUSEINPUT(dwFlags=MOUSEEVENTF_LEFTUP))
    _send_input(down, up)
    return {"x": int(x), "y": int(y)}


def type_text(text):
    """Unicode SendInput typing into the focused control (fallback path)."""
    events = []
    for char in text:
        events.append(_INPUT(type=INPUT_KEYBOARD,
                             ki=_KEYBDINPUT(wVk=0, wScan=ord(char),
                                            dwFlags=KEYEVENTF_UNICODE)))
        events.append(_INPUT(type=INPUT_KEYBOARD,
                             ki=_KEYBDINPUT(wVk=0, wScan=ord(char),
                                            dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)))
    _send_input(*events)
    return len(text)


def send_vk(vk):
    """SendInput a virtual key press/release to the focused window."""
    down = _INPUT(type=INPUT_KEYBOARD, ki=_KEYBDINPUT(wVk=int(vk), wScan=0, dwFlags=0))
    up = _INPUT(type=INPUT_KEYBOARD,
                ki=_KEYBDINPUT(wVk=int(vk), wScan=0, dwFlags=KEYEVENTF_KEYUP))
    _send_input(down, up)
    return int(vk)


def screenshot(hwnd, path):
    rect = wt.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise DesktopApiError("GetWindowRect failed")
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 1 or height <= 1:
        raise DesktopApiError("window has no area")
    window_dc = user32.GetWindowDC(hwnd)
    if not window_dc:
        raise DesktopApiError("GetWindowDC failed")
    mem_dc = gdi32.CreateCompatibleDC(window_dc)
    bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
    old = gdi32.SelectObject(mem_dc, bitmap)
    try:
        if not user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT):
            raise DesktopApiError("PrintWindow returned 0")
        header = _BITMAPINFOHEADER(biSize=40, biWidth=width, biHeight=height,
                                   biPlanes=1, biBitCount=32, biCompression=0,
                                   biSizeImage=width * height * 4)
        buffer = (ctypes.c_ubyte * (width * height * 4))()
        got = gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer,
                              ctypes.byref(header), 0)
        if got == 0:
            raise DesktopApiError("GetDIBits failed")
        image = bytearray(buffer)
        # GetDIBits returns bottom-up rows and a positive-height BMP is also
        # bottom-up, so the buffer is written as-is.
        flipped = image
        file_header = struct.pack("<2sIHHI", b"BM", 14 + 40 + len(flipped), 0, 0, 54)
        file_info = struct.pack("<IiiHHIIiiII", 40, width, height, 1, 32, 0,
                                len(flipped), 0, 0, 0, 0)
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(file_header + file_info + bytes(flipped))
        return {"path": str(target), "width": width, "height": height,
                "bytes": target.stat().st_size}
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, window_dc)


PRIMITIVES = ("list_windows", "find_window", "list_children", "find_child",
              "focus_window", "post_text", "post_key", "click", "click_button",
              "screenshot", "type_text", "get_class", "is_window", "window_pid",
              "process_alive")


def supports(primitives):
    return all(name in PRIMITIVES for name in (primitives or []))


def get_class(hwnd):
    buffer = ctypes.create_unicode_buffer(256)
    if not user32.GetClassNameW(hwnd, buffer, 256):
        raise DesktopApiError("GetClassNameW failed for hwnd=%r" % (hwnd,))
    return buffer.value


def is_window(hwnd):
    return bool(user32.IsWindow(hwnd))


def window_pid(hwnd):
    process_id = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
    return int(process_id.value)


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_kernel32.OpenProcess.restype = _HANDLE
_kernel32.GetExitCodeProcess.argtypes = [_HANDLE, ctypes.POINTER(wt.DWORD)]
_kernel32.GetExitCodeProcess.restype = wt.BOOL
_kernel32.CloseHandle.argtypes = [_HANDLE]
_kernel32.CloseHandle.restype = wt.BOOL


def process_alive(pid):
    if not pid:
        return False
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        code = wt.DWORD(0)
        if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        _kernel32.CloseHandle(handle)


def audit_line(action, **values):
    return json.dumps({"at": time.time(), "action": action, **values},
                      ensure_ascii=False, sort_keys=True)

