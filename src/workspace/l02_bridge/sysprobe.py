"""零依赖系统探针：进程句柄/内存、屏幕几何、自有窗口矩形、Windows ACL。

只读取元数据，不截图、不枚举他人窗口标题（窗口检查只返回标题以
``L02`` 开头的自有窗口，其余标题一律不进入返回值）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
from functools import lru_cache

PROCESS_QUERY_LIMITED = 0x1000
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010


class _MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wt.HANDLE
    k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k.CloseHandle.argtypes = [wt.HANDLE]
    k.GetProcessHandleCount.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    k.GetProcessHandleCount.restype = wt.BOOL
    return k


def _psapi():
    p = ctypes.WinDLL("psapi", use_last_error=True)
    p.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_MEMORY_COUNTERS), wt.DWORD]
    p.GetProcessMemoryInfo.restype = wt.BOOL
    return p


def process_stats(pid: int) -> dict:
    """返回句柄数、工作集、私有内存（MB）；进程已退出时 ok=False。"""
    k, ps = _kernel32(), _psapi()
    handle = k.OpenProcess(PROCESS_QUERY_LIMITED | PROCESS_QUERY_INFORMATION | PROCESS_VM_READ,
                           False, int(pid))
    if not handle:
        return {"ok": False, "pid": int(pid), "error": ctypes.get_last_error()}
    try:
        count = wt.DWORD(0)
        got_handles = bool(k.GetProcessHandleCount(handle, ctypes.byref(count)))
        counters = _MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(_MEMORY_COUNTERS)
        got_mem = bool(ps.GetProcessMemoryInfo(handle, ctypes.byref(counters),
                                               ctypes.sizeof(counters)))
        return {
            "ok": True, "pid": int(pid),
            "handles": int(count.value) if got_handles else None,
            "working_set_mb": round(counters.WorkingSetSize / 1048576.0, 2) if got_mem else None,
            "private_mb": round(counters.PrivateUsage / 1048576.0, 2) if got_mem else None,
        }
    finally:
        k.CloseHandle(handle)


def virtual_screen() -> dict:
    u = ctypes.WinDLL("user32")
    return {
        "virtual_left": u.GetSystemMetrics(76),
        "virtual_top": u.GetSystemMetrics(77),
        "virtual_width": u.GetSystemMetrics(78),
        "virtual_height": u.GetSystemMetrics(79),
        "primary_width": u.GetSystemMetrics(0),
        "primary_height": u.GetSystemMetrics(1),
        "monitors": u.GetSystemMetrics(80),
    }


def windows_with_prefix(prefix: str = "L02") -> list[dict]:
    """只返回标题以 prefix 开头的顶层窗口矩形；其余窗口不读取、不返回。"""
    u = ctypes.WinDLL("user32")
    found: list[dict] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def _cb(hwnd, _lparam):
        length = u.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        u.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
        if not title.startswith(prefix):
            return True
        rect = wt.RECT()
        if u.GetWindowRect(hwnd, ctypes.byref(rect)):
            found.append({
                "title": title,
                "hwnd": int(hwnd),
                "left": int(rect.left), "top": int(rect.top),
                "width": int(rect.right - rect.left),
                "height": int(rect.bottom - rect.top),
            })
        return True

    u.EnumWindows(_cb, 0)
    return found


@lru_cache(maxsize=1)
def current_user() -> str:
    try:
        out = subprocess.run(["whoami"], capture_output=True, text=True, timeout=10)
        name = (out.stdout or "").strip()
        if name:
            return name
    except Exception:
        pass
    return os.environ.get("USERNAME") or ""


def protect_file(path: str) -> dict:
    """把文件 ACL 收紧到当前用户 + SYSTEM（去掉继承的 Users/Everyone）。

    只对 L02 自己新建的 secret / capability / 授权库 / bootstrap 调用。
    """
    user = current_user()
    if not user or not os.path.exists(path):
        return {"ok": False, "path": path, "reason": "no user or no file"}
    grants = [f"{user}:(R,W)", "SYSTEM:(R,W)"]
    cmd = ["icacls", path, "/inheritance:r"]
    for grant in grants:
        cmd += ["/grant:r", grant]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "path": path, "reason": repr(exc)[:120]}
    acl = ""
    try:
        acl = subprocess.run(["icacls", path], capture_output=True, text=True,
                             timeout=20).stdout
    except Exception:
        pass
    leaks = [word for word in ("BUILTIN\\Users", "Everyone", "BUILTIN\\Guests")
             if word.lower() in acl.lower()]
    return {"ok": result.returncode == 0 and not leaks, "path": path,
            "principal": user, "leaks": leaks, "rc": result.returncode}
