"""C04 Windows process lifecycle: identity (pid + creation time), timeout, cancel, tree kill, no orphan."""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path


class NotRunning(RuntimeError):
    pass


_kernel32 = ctypes.windll.kernel32 if os.name == "nt" else None
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def creation_time(pid: int) -> int:
    """Return process creation FILETIME as int, or 0 if unknown/dead."""
    if os.name != "nt":
        return 0
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return 0
    try:
        created = wintypes.FILETIME()
        exit_t = wintypes.FILETIME()
        kernel_t = wintypes.FILETIME()
        user_t = wintypes.FILETIME()
        ok = _kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exit_t),
                                       ctypes.byref(kernel_t), ctypes.byref(user_t))
        if not ok:
            return 0
        return int(created.dwHighDateTime) << 32 | int(created.dwLowDateTime)
    finally:
        _kernel32.CloseHandle(handle)


def exit_code(pid: int) -> int | None:
    if os.name != "nt":
        return None
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        code = wintypes.DWORD()
        if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return None
        return int(code.value)
    finally:
        _kernel32.CloseHandle(handle)


def pid_alive(pid: int) -> bool:
    if os.name != "nt":
        return _posix_alive(pid)
    # 259 = STILL_ACTIVE；已退出但对象仍被句柄持有的进程不会再被当作存活
    return exit_code(int(pid)) == 259


def _posix_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def kill_tree(pid: int) -> dict:
    if os.name == "nt":
        proc = subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                              capture_output=True, text=True, timeout=30)
        return {"rc": proc.returncode, "stdout": proc.stdout[-1000:], "stderr": proc.stderr[-1000:]}
    try:
        os.killpg(int(pid), 9)
        return {"rc": 0}
    except OSError as exc:
        return {"rc": 1, "stderr": str(exc)}


class ManagedProcess:
    def __init__(self, argv, cwd=None, env=None, label=""):
        self.argv = [str(x) for x in argv]
        self.cwd = str(cwd) if cwd else None
        self.env = dict(env or os.environ)
        self.label = label
        self.proc = None
        self.identity = {}

    def start(self):
        if self.proc is not None and self.proc.poll() is None:
            raise RuntimeError("ALREADY_RUNNING")
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        self.proc = subprocess.Popen(self.argv, cwd=self.cwd, env=self.env,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, encoding="utf-8", errors="replace",
                                     creationflags=flags)
        pid = self.proc.pid
        ctime = creation_time(pid)
        self.identity = {"pid": pid, "create_time": ctime, "label": self.label,
                         "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        return self.identity

    def owns(self, pid: int, ctime: int) -> bool:
        """PID 复用保护：pid 相同但创建时间不同就不是同一个进程。"""
        return int(self.identity.get("pid") or 0) == int(pid) and \
            int(self.identity.get("create_time") or 0) == int(ctime)

    def wait(self, timeout: float) -> dict:
        if self.proc is None:
            raise NotRunning("PROCESS_NOT_STARTED")
        try:
            out, err = self.proc.communicate(timeout=timeout)
            return {"status": "EXITED", "rc": self.proc.returncode, "stdout": (out or "")[-2000:],
                    "stderr": (err or "")[-2000:], "pid": self.identity.get("pid")}
        except subprocess.TimeoutExpired:
            return self.cancel(reason="TIMEOUT", grace=0)

    def cancel(self, reason="CANCELLED", grace: float = 2.0) -> dict:
        if self.proc is None:
            raise NotRunning("PROCESS_NOT_STARTED")
        if self.proc.poll() is not None:
            return {"status": "ALREADY_EXITED", "rc": self.proc.returncode,
                    "pid": self.identity.get("pid"), "reason": reason}
        pid = self.proc.pid
        ctime = self.identity.get("create_time") or 0
        if not self.owns(pid, creation_time(pid)):
            return {"status": "PID_IDENTITY_MISMATCH", "pid": pid,
                    "note": "pid 已被别的进程复用；不杀，避免误伤"}
        if grace:
            try:
                self.proc.wait(timeout=grace)
                return {"status": "EXITED_DURING_GRACE", "rc": self.proc.returncode, "pid": pid}
            except subprocess.TimeoutExpired:
                pass
        killed = kill_tree(pid)
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=10)
        return {"status": "TREE_KILLED", "reason": reason, "pid": pid, "kill": killed,
                "alive_after": pid_alive(pid)}


    def kill_now(self) -> dict:
        """强制清理（仅测试/收尾用）；生产取消请走 cancel()。"""
        if self.proc is None:
            raise NotRunning("PROCESS_NOT_STARTED")
        pid = self.proc.pid
        killed = kill_tree(pid)
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=10)
        return {"status": "FORCED_KILL", "pid": pid, "kill": killed}


def no_orphan(pid: int, wait: float = 3.0) -> dict:
    deadline = time.time() + wait
    while time.time() < deadline:
        if not pid_alive(pid):
            return {"pid": pid, "orphan": False}
        time.sleep(0.1)
    return {"pid": pid, "orphan": True}
