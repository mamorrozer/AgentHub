"""客体内部输入执行服务（K04 Phase 4 输入隔离的关键落点）。

约定：
- 本模块只能被 guest_agent 进程加载；主机侧控制器没有任何输入合成代码。
  主机不得用全局 SendInput 点 VMware 窗口 —— 所有点击由客体自己完成。
- 若 agent 跑在物理主机（而非虚拟机）上，默认拒绝合成输入，必须显式
  --allow-host-simulation，并在工作台持续显示 SIMULATION 警示。
- Linux 客体走 xdotool（需客体自己安装）；Windows 客体走 SendInput。
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import time

VK = {
    "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "space": 0x20, "backspace": 0x08,
    "shift": 0x10, "ctrl": 0x11, "alt": 0x12, "win": 0x5B, "up": 0x26, "down": 0x28,
    "left": 0x25, "right": 0x27, "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73,
    "f5": 0x74, "f6": 0x75, "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79,
    "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
}


class InputRefused(Exception):
    pass


def machine_kind() -> dict:
    """判定当前进程是否在 VM 内（用于决定能否合成输入）。"""
    info = {"os": sys.platform, "vendor": "", "product": "", "virtual": False}
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\BIOS") as k:
                for key, name in (("SystemManufacturer", "vendor"), ("SystemProductName", "product")):
                    try:
                        info[name] = str(winreg.QueryValueEx(k, key)[0])
                    except OSError:
                        pass
        except Exception:
            pass
        blob = f"{info['vendor']} {info['product']}".lower()
        info["virtual"] = any(s in blob for s in ("vmware", "virtual", "qemu", "kvm", "hyper-v"))
    else:
        blob = ""
        for p in ("/sys/class/dmi/id/sys_vendor", "/sys/class/dmi/id/product_name"):
            try:
                blob += open(p).read().lower()
            except OSError:
                pass
        info["vendor"], info["product"] = blob[:64], ""
        info["virtual"] = any(s in blob for s in ("vmware", "kvm", "qemu", "virtual"))
    return info


if os.name == "nt":
    from ctypes import wintypes as _wt

    ULONG_PTR = ctypes.c_size_t

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", _wt.LONG), ("dy", _wt.LONG), ("mouseData", _wt.DWORD),
                    ("dwFlags", _wt.DWORD), ("time", _wt.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", _wt.WORD), ("wScan", _wt.WORD), ("dwFlags", _wt.DWORD),
                    ("time", _wt.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", _wt.DWORD), ("wParamL", _wt.WORD), ("wParamH", _wt.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", _wt.DWORD), ("u", _INPUTUNION)]

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(_INPUT), ctypes.c_int]
    _user32.SendInput.restype = ctypes.c_uint
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int

    _MOUSEEVENTF = dict(MOVE=0x0001, LEFTDOWN=0x0002, LEFTUP=0x0004,
                        RIGHTDOWN=0x0008, RIGHTUP=0x0010, ABSOLUTE=0x8000)
    _KEYEVENTF = dict(EXTENDEDKEY=0x0001, KEYUP=0x0002, UNICODE=0x0004)


def _send(inputs) -> None:
    n = _user32.SendInput(len(inputs), inputs, ctypes.sizeof(_INPUT))
    if n != len(inputs):
        raise InputRefused(f"SendInput blocked ({n}/{len(inputs)})")


class InputExecutor:
    """客体侧输入执行器。所有动作先过策略检查再落地，并逐条留痕。"""

    def __init__(self, dry_run: bool = False, allow_host_simulation: bool = False,
                 audit=None, linux_display: str | None = None):
        self.dry_run = dry_run
        self.machine = machine_kind()
        self.allow_host_simulation = allow_host_simulation
        self.audit = audit or (lambda event, payload: None)
        self.linux_display = linux_display or os.environ.get("DISPLAY", ":0")
        self.actions = 0
        if not self.machine["virtual"] and not allow_host_simulation and not dry_run:
            raise InputRefused(
                "agent 未运行在虚拟机内：拒绝合成输入（需 --allow-host-simulation 明确开启模拟）"
            )

    # -- policy -----------------------------------------------------------
    def _check(self) -> None:
        if self.dry_run:
            return
        if not self.machine["virtual"] and not self.allow_host_simulation:
            raise InputRefused("host input synthesis not authorized")

    # -- primitives -------------------------------------------------------
    def click(self, x: int, y: int, button: str = "left") -> dict:
        self._check()
        self.actions += 1
        self.audit("input_click", {"x": x, "y": y, "button": button, "dry_run": self.dry_run})
        if self.dry_run:
            return {"ok": True, "dry_run": True, "x": x, "y": y, "button": button}
        if os.name == "nt":
            sw = max(1, _user32.GetSystemMetrics(0))
            sh = max(1, _user32.GetSystemMetrics(1))
            nx, ny = int(x * 65535 / (sw - 1)), int(y * 65535 / (sh - 1))
            down = _MOUSEEVENTF["LEFTDOWN"] if button == "left" else _MOUSEEVENTF["RIGHTDOWN"]
            up = _MOUSEEVENTF["LEFTUP"] if button == "left" else _MOUSEEVENTF["RIGHTUP"]
            seq = [
                _INPUT(type=0, mi=_MOUSEINPUT(nx, ny, 0, _MOUSEEVENTF["MOVE"] | _MOUSEEVENTF["ABSOLUTE"], 0, 0)),
                _INPUT(type=0, mi=_MOUSEINPUT(nx, ny, 0, down, 0, 0)),
                _INPUT(type=0, mi=_MOUSEINPUT(nx, ny, 0, up, 0, 0)),
            ]
            _send(seq)
            return {"ok": True, "x": x, "y": y, "button": button}
        self._xdotool(["mousemove", str(x), str(y), "click", "1" if button == "left" else "3"])
        return {"ok": True, "x": x, "y": y, "button": button}

    def key(self, name: str, times: int = 1) -> dict:
        self._check()
        self.actions += 1
        self.audit("input_key", {"key": name, "times": times, "dry_run": self.dry_run})
        if self.dry_run:
            return {"ok": True, "dry_run": True, "key": name, "times": times}
        if os.name == "nt":
            vk = VK.get(name.lower())
            if vk is None:
                raise InputRefused(f"unsupported key: {name}")
            seq = []
            for _ in range(max(1, times)):
                seq.append(_INPUT(type=1, ki=_KEYBDINPUT(vk, 0, 0, 0, 0)))
                seq.append(_INPUT(type=1, ki=_KEYBDINPUT(vk, 0, _KEYEVENTF["KEYUP"], 0, 0)))
            _send(seq)
            return {"ok": True, "key": name, "times": times}
        for _ in range(max(1, times)):
            self._xdotool(["key", name])
        return {"ok": True, "key": name, "times": times}

    def type_text(self, text: str) -> dict:
        self._check()
        if len(text) > 2000:
            raise InputRefused("text too long for single type op (max 2000)")
        self.actions += 1
        self.audit("input_type", {"chars": len(text), "dry_run": self.dry_run,
                                 "preview": text[:24]})
        if self.dry_run:
            return {"ok": True, "dry_run": True, "chars": len(text)}
        if os.name == "nt":
            seq = []
            for ch in text:
                code = ord(ch)
                seq.append(_INPUT(type=1, ki=_KEYBDINPUT(0, code, _KEYEVENTF["UNICODE"], 0, 0)))
                seq.append(_INPUT(type=1, ki=_KEYBDINPUT(0, code, _KEYEVENTF["UNICODE"] | _KEYEVENTF["KEYUP"], 0, 0)))
            _send(seq)
            return {"ok": True, "chars": len(text)}
        self._xdotool(["type", "--clearmodifiers", text])
        return {"ok": True, "chars": len(text)}

    def _xdotool(self, args: list[str]) -> None:
        exe = shutil.which("xdotool")
        if not exe:
            raise InputRefused("xdotool not installed in guest")
        env = dict(os.environ, DISPLAY=self.linux_display)
        r = subprocess.run([exe, *args], capture_output=True, text=True, timeout=10, env=env)
        if r.returncode != 0:
            raise InputRefused(f"xdotool failed: {r.stderr.strip()[:120]}")

    def stats(self) -> dict:
        return {"actions": self.actions, "dry_run": self.dry_run,
                "machine": self.machine, "allow_host_simulation": self.allow_host_simulation}
