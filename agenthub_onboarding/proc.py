# -*- coding: utf-8 -*-
"""Bounded child processes.

Two guarantees the shipped installer did not have:

1. every step has a deadline and streams progress line by line;
2. on timeout only the child tree *this caller created* is terminated - by the
   Job Object that owns it, or by ``taskkill /PID <pid> /T`` on that pid.
   Nothing is ever killed by image name, by port, or by "all python.exe".

A failure always carries the last output lines and a stable code so the wizard
and the doctor can attribute it (see ``diagnostics``).
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000

_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JobObjectExtendedLimitInformation = 9


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class OwnedJob:
    """A Job Object holding exactly one child tree (Windows only)."""

    def __init__(self, name: str = ""):
        self.handle = None
        self.reason = ""
        if os.name != "nt":
            self.reason = "NOT_WINDOWS"
            return
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.restype = ctypes.c_void_p
            self.handle = kernel32.CreateJobObjectW(None, None)
            if not self.handle:
                self.reason = "CREATE_FAILED:%s" % ctypes.get_last_error()
                return
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = kernel32.SetInformationJobObject(
                ctypes.c_void_p(self.handle), _JobObjectExtendedLimitInformation,
                ctypes.byref(info), ctypes.sizeof(info))
            if not ok:
                self.reason = "SET_INFO_FAILED:%s" % ctypes.get_last_error()
                self.close()
        except Exception as exc:  # noqa: BLE001
            self.reason = "%s: %s" % (type(exc).__name__, exc)
            self.handle = None

    def assign(self, pid: int) -> bool:
        if not self.handle:
            return False
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = ctypes.c_void_p
            proc = kernel32.OpenProcess(0x0100 | 0x0400, False, int(pid))  # SET_QUOTA|QUERY_INFO
            if not proc:
                self.reason = "OPEN_FAILED:%s" % ctypes.get_last_error()
                return False
            try:
                ok = kernel32.AssignProcessToJobObject(ctypes.c_void_p(self.handle),
                                                       ctypes.c_void_p(proc))
                if not ok:
                    self.reason = "ASSIGN_FAILED:%s" % ctypes.get_last_error()
                return bool(ok)
            finally:
                kernel32.CloseHandle(ctypes.c_void_p(proc))
        except Exception as exc:  # noqa: BLE001
            self.reason = "%s: %s" % (type(exc).__name__, exc)
            return False

    def kill(self) -> bool:
        if not self.handle:
            return False
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            return bool(kernel32.TerminateJobObject(ctypes.c_void_p(self.handle), 1))
        except Exception:  # noqa: BLE001
            return False

    def close(self) -> None:
        if self.handle:
            try:
                ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(
                    ctypes.c_void_p(self.handle))
            except Exception:  # noqa: BLE001
                pass
            self.handle = None


def _kill_tree(pid: int, job: "OwnedJob | None") -> str:
    """Terminate only the child tree rooted at ``pid``.  Returns the method used."""
    if job and job.handle and job.kill():
        return "job-object"
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                           capture_output=True, text=True, timeout=20)
            return "taskkill-pid-tree"
        except Exception:  # noqa: BLE001
            return "none"
    try:
        os.kill(int(pid), 9)
        return "sigkill"
    except OSError:
        return "none"


def run_bounded(argv, *, cwd, timeout: float, label: str, log_dir: Path | None = None,
                env: dict | None = None, on_line=None, quiet: bool = False) -> dict:
    """Run one step; stream output; kill only this child tree on timeout."""
    started = time.time()
    log_path = None
    log_handle = None
    if log_dir is not None:
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = Path(log_dir) / ("%s-%s.log" % (label, time.strftime("%Y%m%d-%H%M%S")))
            log_handle = log_path.open("a", encoding="utf-8", errors="replace")
        except OSError:
            log_path, log_handle = None, None

    child_env = dict(os.environ)
    child_env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    if env:
        child_env.update({str(k): str(v) for k, v in env.items() if v is not None})
    flags = 0
    if os.name == "nt":
        flags = CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    try:
        proc = subprocess.Popen(
            [str(a) for a in argv], cwd=str(cwd), env=child_env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=flags, close_fds=True)
    except OSError as exc:
        if log_handle:
            log_handle.write("SPAWN_FAILED: %s\n" % exc)
            log_handle.close()
        return {"ok": False, "rc": None, "code": "E_SPAWN", "label": label,
                "detail": "%s: %s" % (type(exc).__name__, exc),
                "timed_out": False, "duration_ms": int((time.time() - started) * 1000),
                "log": str(log_path) if log_path else "", "tail": "", "kill": "none"}

    job = OwnedJob(label) if os.name == "nt" else None
    job_ok = bool(job and job.assign(proc.pid))
    tail: list[str] = []
    lock = threading.Lock()

    def _reader():
        try:
            for line in proc.stdout:
                text = line.rstrip("\n")
                with lock:
                    tail.append(text)
                    del tail[:-300]
                if log_handle:
                    log_handle.write(text + "\n")
                    log_handle.flush()
                if on_line and text.strip():
                    try:
                        on_line(text)
                    except Exception:  # noqa: BLE001
                        pass
        except Exception:  # noqa: BLE001
            pass

    thread = threading.Thread(target=_reader, daemon=True)
    thread.start()

    timed_out = False
    try:
        proc.wait(timeout=max(1.0, float(timeout)))
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_method = _kill_tree(proc.pid, job)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pass
    else:
        kill_method = "not-needed"
    thread.join(timeout=10)
    if job:
        job.close()
    if log_handle:
        if timed_out:
            log_handle.write("\n[AF04] STEP TIMEOUT after %.0fs; killed by %s (pid %s)\n"
                             % (timeout, kill_method, proc.pid))
        log_handle.write("[AF04] exit=%s duration=%.1fs\n" % (proc.returncode, time.time() - started))
        log_handle.close()
    with lock:
        tail_text = "\n".join(tail[-40:])
    rc = proc.returncode
    ok = (not timed_out) and rc == 0
    return {"ok": ok, "rc": rc, "timed_out": timed_out, "label": label,
            "code": "OK" if ok else ("E_TIMEOUT" if timed_out else "E_EXIT_%s" % rc),
            "duration_ms": int((time.time() - started) * 1000),
            "timeout_s": timeout, "log": str(log_path) if log_path else "",
            "tail": tail_text, "kill": kill_method, "pid": proc.pid,
            "job_object": job_ok, "job_note": (job.reason if job else "")}


def pip_progress(line: str) -> str:
    """Turn pip noise into one short progress line (percentage when known)."""
    text = line.strip()
    low = text.lower()
    if low.startswith("collecting "):
        return "解析依赖 " + text.split("Collecting ", 1)[-1].split(" (from", 1)[0]
    if low.startswith("installing collected packages"):
        return "安装 " + text.split(":", 1)[-1].strip()
    if low.startswith("successfully installed"):
        return "完成 " + text.split("Successfully installed", 1)[-1].strip()
    if "download" in low or low.startswith("looking in links"):
        return "离线索引 " + text
    if low.startswith("error") or "could not" in low or "no matching distribution" in low:
        return "错误 " + text
    return ""
