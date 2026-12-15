"""Minimal, audited Windows process/token/Job-Object primitives.

Only what the launch broker needs.  No account is created, no privilege is
enabled and no service is touched.  ``CreateProcessW`` is called with
``CREATE_SUSPENDED`` so the child can be assigned to a Job Object and measured
before any user code runs.
"""
from __future__ import annotations

import ctypes
import os
import struct
import subprocess
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

HANDLE = wintypes.HANDLE
DWORD = wintypes.DWORD
BOOL = wintypes.BOOL
LPVOID = ctypes.c_void_p
LPCWSTR = wintypes.LPCWSTR
LPWSTR = wintypes.LPWSTR

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004
OPEN_EXISTING = 3
CREATE_ALWAYS = 2
FILE_ATTRIBUTE_NORMAL = 0x80
INVALID_HANDLE_VALUE = HANDLE(-1).value
HANDLE_FLAG_INHERIT = 0x1
STARTF_USESTDHANDLES = 0x100
CREATE_SUSPENDED = 0x00000004
CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_NO_WINDOW = 0x08000000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001
SYNCHRONIZE = 0x00100000
PROCESS_REATTACH_ACCESS = (PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SET_QUOTA
                           | PROCESS_TERMINATE | SYNCHRONIZE)
TOKEN_QUERY = 0x0008
TOKEN_ADJUST_DEFAULT = 0x0080
TOKEN_ASSIGN_PRIMARY = 0x0001
TOKEN_DUPLICATE = 0x0002
TOKEN_IMPERSONATE = 0x0004
TOKEN_ADJUST_PRIVILEGES = 0x0020
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258
STILL_ACTIVE = 259
ERROR_INSUFFICIENT_BUFFER = 122
ERROR_NONE_MAPPED = 1332
ERROR_ALREADY_EXISTS = 183

JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION_CLASS = 1
TH32CS_SNAPPROCESS = 0x00000002

TOKEN_USER_CLASS = 1
TOKEN_GROUPS_CLASS = 2
TOKEN_TYPE_CLASS = 8
TOKEN_SESSION_ID_CLASS = 12
TOKEN_ELEVATION_TYPE_CLASS = 18
TOKEN_RESTRICTED_SIDS_CLASS = 11
TOKEN_ELEVATION_CLASS = 20
TOKEN_INTEGRITY_LEVEL_CLASS = 25
TOKEN_IS_APPCONTAINER_CLASS = 29


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", DWORD), ("dwHighDateTime", DWORD)]


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", DWORD), ("lpSecurityDescriptor", LPVOID),
                ("bInheritHandle", BOOL)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", HANDLE), ("hThread", HANDLE),
                ("dwProcessId", DWORD), ("dwThreadId", DWORD)]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", DWORD), ("lpReserved", LPWSTR), ("lpDesktop", LPWSTR),
        ("lpTitle", LPWSTR), ("dwX", DWORD), ("dwY", DWORD),
        ("dwXSize", DWORD), ("dwYSize", DWORD),
        ("dwXCountChars", DWORD), ("dwYCountChars", DWORD),
        ("dwFillAttribute", DWORD), ("dwFlags", DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
        ("lpReserved2", LPVOID), ("hStdInput", HANDLE),
        ("hStdOutput", HANDLE), ("hStdError", HANDLE),
    ]


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", LPVOID), ("Attributes", DWORD)]


class TOKEN_USER(ctypes.Structure):
    _fields_ = [("User", SID_AND_ATTRIBUTES)]


class TOKEN_GROUPS(ctypes.Structure):
    _fields_ = [("GroupCount", DWORD), ("Groups", SID_AND_ATTRIBUTES * 1)]


class TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [("Label", SID_AND_ATTRIBUTES)]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong)]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", DWORD),
        ("SchedulingClass", DWORD),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_longlong),
        ("TotalKernelTime", ctypes.c_longlong),
        ("ThisPeriodTotalUserTime", ctypes.c_longlong),
        ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
        ("TotalPageFaultCount", DWORD),
        ("TotalProcesses", DWORD),
        ("ActiveProcesses", DWORD),
        ("TotalTerminatedProcesses", DWORD),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", DWORD), ("cntUsage", DWORD), ("th32ProcessID", DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", DWORD),
        ("cntThreads", DWORD), ("th32ParentProcessID", DWORD),
        ("pcPriClassBase", ctypes.c_long), ("dwFlags", DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


# prototypes ----------------------------------------------------------------
kernel32.CreateProcessW.argtypes = [
    LPCWSTR, LPWSTR, ctypes.POINTER(SECURITY_ATTRIBUTES),
    ctypes.POINTER(SECURITY_ATTRIBUTES), BOOL, DWORD, LPVOID, LPCWSTR,
    ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION)]
kernel32.CreateProcessW.restype = BOOL
advapi32.CreateProcessAsUserW.argtypes = [
    HANDLE, LPCWSTR, LPWSTR, ctypes.POINTER(SECURITY_ATTRIBUTES),
    ctypes.POINTER(SECURITY_ATTRIBUTES), BOOL, DWORD, LPVOID, LPCWSTR,
    ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION)]
advapi32.CreateProcessAsUserW.restype = BOOL
kernel32.OpenProcessToken.argtypes = [HANDLE, DWORD, ctypes.POINTER(HANDLE)]
kernel32.OpenProcessToken.restype = BOOL
advapi32.GetTokenInformation.argtypes = [HANDLE, ctypes.c_int, LPVOID, DWORD,
                                        ctypes.POINTER(DWORD)]
advapi32.GetTokenInformation.restype = BOOL
advapi32.LookupAccountSidW.argtypes = [
    LPCWSTR, LPVOID, LPWSTR, ctypes.POINTER(DWORD), LPWSTR,
    ctypes.POINTER(DWORD), ctypes.POINTER(DWORD)]
advapi32.LookupAccountSidW.restype = BOOL
advapi32.LookupAccountNameW.argtypes = [
    LPCWSTR, LPCWSTR, LPVOID, ctypes.POINTER(DWORD), LPWSTR,
    ctypes.POINTER(DWORD), ctypes.POINTER(DWORD)]
advapi32.LookupAccountNameW.restype = BOOL
advapi32.ConvertSidToStringSidW.argtypes = [LPVOID, ctypes.POINTER(LPWSTR)]
advapi32.ConvertSidToStringSidW.restype = BOOL
advapi32.ConvertStringSidToSidW.argtypes = [LPCWSTR, ctypes.POINTER(LPVOID)]
advapi32.ConvertStringSidToSidW.restype = BOOL
advapi32.GetLengthSid.argtypes = [LPVOID]
advapi32.GetLengthSid.restype = DWORD
advapi32.CreateRestrictedToken.argtypes = [
    HANDLE, DWORD, DWORD, LPVOID, DWORD, LPVOID, DWORD, LPVOID,
    ctypes.POINTER(HANDLE)]
advapi32.CreateRestrictedToken.restype = BOOL
advapi32.SetTokenInformation.argtypes = [HANDLE, ctypes.c_int, LPVOID, DWORD]
advapi32.SetTokenInformation.restype = BOOL
advapi32.LogonUserW.argtypes = [LPCWSTR, LPCWSTR, LPCWSTR, DWORD, DWORD,
                                ctypes.POINTER(HANDLE)]
advapi32.LogonUserW.restype = BOOL
kernel32.LocalFree.argtypes = [LPVOID]
kernel32.CreateJobObjectW.argtypes = [ctypes.POINTER(SECURITY_ATTRIBUTES), LPCWSTR]
kernel32.CreateJobObjectW.restype = HANDLE
kernel32.SetInformationJobObject.argtypes = [HANDLE, ctypes.c_int, LPVOID, DWORD]
kernel32.SetInformationJobObject.restype = BOOL
kernel32.QueryInformationJobObject.argtypes = [HANDLE, ctypes.c_int, LPVOID,
                                              DWORD, ctypes.POINTER(DWORD)]
kernel32.QueryInformationJobObject.restype = BOOL
kernel32.AssignProcessToJobObject.argtypes = [HANDLE, HANDLE]
kernel32.AssignProcessToJobObject.restype = BOOL
kernel32.TerminateJobObject.argtypes = [HANDLE, DWORD]
kernel32.TerminateJobObject.restype = BOOL
kernel32.IsProcessInJob.argtypes = [HANDLE, HANDLE, ctypes.POINTER(BOOL)]
kernel32.IsProcessInJob.restype = BOOL
kernel32.WaitForSingleObject.argtypes = [HANDLE, DWORD]
kernel32.WaitForSingleObject.restype = DWORD
kernel32.TerminateProcess.argtypes = [HANDLE, DWORD]
kernel32.TerminateProcess.restype = BOOL
kernel32.GetExitCodeProcess.argtypes = [HANDLE, ctypes.POINTER(DWORD)]
kernel32.GetExitCodeProcess.restype = BOOL
kernel32.ResumeThread.argtypes = [HANDLE]
kernel32.ResumeThread.restype = DWORD
kernel32.CloseHandle.argtypes = [HANDLE]
kernel32.CloseHandle.restype = BOOL
kernel32.GetProcessTimes.argtypes = [HANDLE, ctypes.POINTER(FILETIME),
                                     ctypes.POINTER(FILETIME),
                                     ctypes.POINTER(FILETIME),
                                     ctypes.POINTER(FILETIME)]
kernel32.GetProcessTimes.restype = BOOL
kernel32.QueryFullProcessImageNameW.argtypes = [HANDLE, DWORD, LPWSTR,
                                                ctypes.POINTER(DWORD)]
kernel32.QueryFullProcessImageNameW.restype = BOOL
kernel32.OpenProcess.argtypes = [DWORD, BOOL, DWORD]
kernel32.OpenProcess.restype = HANDLE
kernel32.GetProcessId.argtypes = [HANDLE]
kernel32.GetProcessId.restype = DWORD
kernel32.GetCurrentProcess.argtypes = []
kernel32.GetCurrentProcess.restype = HANDLE
kernel32.CreatePipe.argtypes = [ctypes.POINTER(HANDLE), ctypes.POINTER(HANDLE),
                                ctypes.POINTER(SECURITY_ATTRIBUTES), DWORD]
kernel32.CreatePipe.restype = BOOL
kernel32.CreateFileW.argtypes = [LPCWSTR, DWORD, DWORD,
                                 ctypes.POINTER(SECURITY_ATTRIBUTES), DWORD,
                                 DWORD, HANDLE]
kernel32.CreateFileW.restype = HANDLE
kernel32.SetHandleInformation.argtypes = [HANDLE, DWORD, DWORD]
kernel32.SetHandleInformation.restype = BOOL
kernel32.CreateToolhelp32Snapshot.argtypes = [DWORD, DWORD]
kernel32.CreateToolhelp32Snapshot.restype = HANDLE
kernel32.Process32FirstW.argtypes = [HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32FirstW.restype = BOOL
kernel32.Process32NextW.argtypes = [HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = BOOL


def _win_error(prefix: str) -> OSError:
    code = ctypes.get_last_error()
    return OSError(code, f"{prefix}: {ctypes.FormatError(code)}")


def _check_handle(handle, prefix: str):
    if not handle or handle == INVALID_HANDLE_VALUE:
        raise _win_error(prefix)
    return handle


def sid_to_string(sid_ptr) -> str:
    if not sid_ptr:
        raise ValueError("null SID")
    text = LPWSTR()
    if not advapi32.ConvertSidToStringSidW(LPVOID(sid_ptr), ctypes.byref(text)):
        raise _win_error("ConvertSidToStringSidW")
    try:
        return str(text.value)
    finally:
        kernel32.LocalFree(ctypes.cast(text, LPVOID))


def string_to_sid(text: str):
    sid = LPVOID()
    if not advapi32.ConvertStringSidToSidW(text, ctypes.byref(sid)):
        raise _win_error("ConvertStringSidToSidW")
    return sid


def _token_buffer(token: HANDLE, info_class: int):
    size = DWORD(0)
    advapi32.GetTokenInformation(token, info_class, None, 0, ctypes.byref(size))
    if size.value == 0:
        raise _win_error(f"GetTokenInformation({info_class}) size")
    buf = ctypes.create_string_buffer(size.value)
    if not advapi32.GetTokenInformation(token, info_class, buf, size.value,
                                       ctypes.byref(size)):
        raise _win_error(f"GetTokenInformation({info_class})")
    return buf


def _token_dword(token: HANDLE, info_class: int) -> int:
    raw = _token_buffer(token, info_class)
    return int.from_bytes(raw.raw[:4], "little")


def _token_groups(token: HANDLE, info_class: int) -> list[str]:
    buf = _token_buffer(token, info_class)
    raw = buf.raw
    count = int.from_bytes(raw[:4], "little")
    if count == 0:
        return []
    if count > 1024:
        raise ValueError("token group count is implausible")
    offset = TOKEN_GROUPS.Groups.offset
    out = []
    for index in range(count):
        entry = SID_AND_ATTRIBUTES.from_buffer(
            buf, offset + index * ctypes.sizeof(SID_AND_ATTRIBUTES))
        out.append(sid_to_string(entry.Sid))
    return out


INTEGRITY_NAMES = {
    0x0000: "UNTRUSTED",
    0x1000: "LOW",
    0x2000: "MEDIUM",
    0x3000: "HIGH",
    0x4000: "SYSTEM",
    0x5000: "PROTECTED",
}


def _integrity_name(token: HANDLE) -> str:
    buf = _token_buffer(token, TOKEN_INTEGRITY_LEVEL_CLASS)
    label = TOKEN_MANDATORY_LABEL.from_buffer(buf, 0)
    sid = sid_to_string(label.Label.Sid)
    try:
        rid = int(sid.rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return f"UNKNOWN({sid})"
    return INTEGRITY_NAMES.get(rid, f"RID_{rid}")


def _lookup_sid(sid_ptr) -> dict:
    name_len = DWORD(0)
    domain_len = DWORD(0)
    sid_type = DWORD(0)
    advapi32.LookupAccountSidW(None, LPVOID(sid_ptr), None, ctypes.byref(name_len),
                              None, ctypes.byref(domain_len), ctypes.byref(sid_type))
    err = ctypes.get_last_error()
    if not name_len.value:
        return {"username": None, "domain": None, "error": err}
    name = ctypes.create_unicode_buffer(name_len.value)
    domain = ctypes.create_unicode_buffer(domain_len.value)
    if not advapi32.LookupAccountSidW(None, LPVOID(sid_ptr), name,
                                      ctypes.byref(name_len), domain,
                                      ctypes.byref(domain_len),
                                      ctypes.byref(sid_type)):
        return {"username": None, "domain": None, "error": ctypes.get_last_error()}
    return {"username": name.value, "domain": domain.value, "error": 0}


def measure_token(token: HANDLE) -> dict:
    user_buf = _token_buffer(token, TOKEN_USER_CLASS)
    token_user = TOKEN_USER.from_buffer(user_buf, 0)
    sid = sid_to_string(token_user.User.Sid)
    lookup = _lookup_sid(token_user.User.Sid)
    try:
        restricted = len(_token_groups(token, TOKEN_RESTRICTED_SIDS_CLASS))
    except OSError:
        restricted = 0
    token_type = _token_dword(token, TOKEN_TYPE_CLASS)
    session = _token_dword(token, TOKEN_SESSION_ID_CLASS)
    try:
        appcontainer = bool(_token_dword(token, TOKEN_IS_APPCONTAINER_CLASS))
    except OSError:
        appcontainer = False
    try:
        elevation = bool(_token_dword(token, TOKEN_ELEVATION_CLASS))
    except OSError:
        elevation = False
    try:
        elevation_type = _token_dword(token, TOKEN_ELEVATION_TYPE_CLASS)
    except OSError:
        elevation_type = 0
    return {
        "sid": sid,
        "username": lookup.get("username"),
        "domain": lookup.get("domain"),
        "integrity": _integrity_name(token),
        "token_type": "PRIMARY" if token_type == 1 else "IMPERSONATION",
        "session_id": session,
        "appcontainer": appcontainer,
        "restricted_sid_count": restricted,
        "elevated": elevation,
        "elevation_type": elevation_type,
    }


def measure_process(handle: HANDLE) -> dict:
    creation = FILETIME()
    exit_time = FILETIME()
    kernel = FILETIME()
    user = FILETIME()
    if not kernel32.GetProcessTimes(handle, ctypes.byref(creation),
                                    ctypes.byref(exit_time),
                                    ctypes.byref(kernel), ctypes.byref(user)):
        raise _win_error("GetProcessTimes")
    ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
    pid = int(kernel32.GetProcessId(handle))
    image = ""
    size = DWORD(2048)
    buf = ctypes.create_unicode_buffer(size.value)
    if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
        image = buf.value
    token = HANDLE()
    if not kernel32.OpenProcessToken(handle, TOKEN_QUERY, ctypes.byref(token)):
        raise _win_error("OpenProcessToken(child)")
    try:
        token_info = measure_token(token)
    finally:
        kernel32.CloseHandle(token)
    exit_code = DWORD(0)
    if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
        raise _win_error("GetExitCodeProcess")
    return {
        "pid": pid,
        "creation_ticks": int(ticks),
        "process_start_time_utc": filetime_to_utc(ticks),
        "image_path": image,
        "exit_code": int(exit_code.value),
        **token_info,
    }


def filetime_to_utc(ticks: int) -> str:
    stamp = datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(
        microseconds=ticks // 10)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def measure_current_process() -> dict:
    proc = kernel32.GetCurrentProcess()
    token = HANDLE()
    if not kernel32.OpenProcessToken(proc, TOKEN_QUERY, ctypes.byref(token)):
        raise _win_error("OpenProcessToken(current)")
    try:
        return measure_token(token)
    finally:
        kernel32.CloseHandle(token)


def probe_account(account: str) -> dict:
    if not account:
        return {"exists": False, "sid": "", "username": None, "error": 87}
    sid_size = DWORD(0)
    domain_size = DWORD(0)
    sid_type = DWORD(0)
    advapi32.LookupAccountNameW(None, account, None, ctypes.byref(sid_size),
                                None, ctypes.byref(domain_size), ctypes.byref(sid_type))
    err = ctypes.get_last_error()
    if not sid_size.value:
        return {"exists": False, "sid": "", "username": None, "error": err}
    sid_buf = ctypes.create_string_buffer(sid_size.value)
    domain = ctypes.create_unicode_buffer(max(domain_size.value, 1))
    if not advapi32.LookupAccountNameW(None, account, sid_buf, ctypes.byref(sid_size),
                                       domain, ctypes.byref(domain_size),
                                       ctypes.byref(sid_type)):
        return {"exists": False, "sid": "", "username": None,
                "error": ctypes.get_last_error()}
    sid = sid_to_string(ctypes.cast(sid_buf, LPVOID))
    return {"exists": True, "sid": sid, "username": account,
            "domain": domain.value, "sid_type": int(sid_type.value), "error": 0}


def probe_job_lifecycle(active_limit: int = 16) -> dict:
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return {"supported": False, "code": "CREATE_JOB_FAILED",
                "detail": str(_win_error("CreateJobObject")), "flags": 0,
                "active_limit": 0}
    flags = (JOB_OBJECT_LIMIT_ACTIVE_PROCESS
             | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
             | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = flags
    info.BasicLimitInformation.ActiveProcessLimit = int(active_limit)
    try:
        if not kernel32.SetInformationJobObject(
                job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                ctypes.byref(info), ctypes.sizeof(info)):
            return {"supported": False, "code": "SET_JOB_LIMITS_FAILED",
                    "detail": str(_win_error("SetInformationJobObject")),
                    "flags": 0, "active_limit": 0}
        return {"supported": True, "code": "JOB_LIFECYCLE_AVAILABLE",
                "detail": "Job Object created with active-process and kill-on-close limits",
                "flags": flags, "active_limit": int(active_limit)}
    finally:
        kernel32.CloseHandle(job)


def create_job(*, kill_on_close: bool, active_limit: int = 16) -> tuple[HANDLE, int]:
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise _win_error("CreateJobObject")
    flags = JOB_OBJECT_LIMIT_ACTIVE_PROCESS | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
    if kill_on_close:
        flags |= JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = flags
    info.BasicLimitInformation.ActiveProcessLimit = int(active_limit)
    if not kernel32.SetInformationJobObject(
            job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            ctypes.byref(info), ctypes.sizeof(info)):
        kernel32.CloseHandle(job)
        raise _win_error("SetInformationJobObject")
    return job, flags


def assign_process_to_job(job: HANDLE, process: HANDLE) -> None:
    if not kernel32.AssignProcessToJobObject(job, process):
        raise _win_error("AssignProcessToJobObject")
    inside = BOOL(0)
    if not kernel32.IsProcessInJob(process, job, ctypes.byref(inside)):
        raise _win_error("IsProcessInJob")
    if not inside.value:
        raise OSError(0, "process is not inside the assigned Job Object")


def job_active_processes(job: HANDLE) -> int:
    info = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
    returned = DWORD(0)
    if not kernel32.QueryInformationJobObject(
            job, JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION_CLASS,
            ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(returned)):
        raise _win_error("QueryInformationJobObject")
    return int(info.ActiveProcesses)


def terminate_job(job: HANDLE, exit_code: int = 1) -> None:
    if not kernel32.TerminateJobObject(job, exit_code):
        raise _win_error("TerminateJobObject")


def is_process_alive(process: HANDLE) -> bool:
    code = DWORD(0)
    if not kernel32.GetExitCodeProcess(process, ctypes.byref(code)):
        raise _win_error("GetExitCodeProcess")
    return code.value == STILL_ACTIVE


def get_exit_code(process: HANDLE) -> int:
    code = DWORD(0)
    if not kernel32.GetExitCodeProcess(process, ctypes.byref(code)):
        raise _win_error("GetExitCodeProcess")
    return int(code.value)


def wait_process(process: HANDLE, timeout_ms: int) -> bool:
    """True if signalled, False on timeout."""
    result = kernel32.WaitForSingleObject(process, max(0, int(timeout_ms)))
    if result == WAIT_OBJECT_0:
        return True
    if result == WAIT_TIMEOUT:
        return False
    raise _win_error("WaitForSingleObject")


def open_process_for_reattach(pid: int, expected_ticks: int) -> HANDLE:
    handle = kernel32.OpenProcess(PROCESS_REATTACH_ACCESS, False, int(pid))
    if not handle:
        raise OSError(87, f"process {pid} is gone or inaccessible")
    creation = FILETIME()
    exit_time = FILETIME()
    kernel = FILETIME()
    user = FILETIME()
    if not kernel32.GetProcessTimes(handle, ctypes.byref(creation),
                                    ctypes.byref(exit_time),
                                    ctypes.byref(kernel), ctypes.byref(user)):
        kernel32.CloseHandle(handle)
        raise _win_error("GetProcessTimes(reattach)")
    ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
    if int(ticks) != int(expected_ticks):
        kernel32.CloseHandle(handle)
        raise OSError(87, "PID was reused: process creation time differs")
    return handle


def descendants_of(pid: int) -> list[int]:
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == INVALID_HANDLE_VALUE:
        raise _win_error("CreateToolhelp32Snapshot")
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    parent_map = {}
    try:
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            parent_map[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    out = []
    frontier = [int(pid)]
    seen = set(frontier)
    while frontier:
        parent = frontier.pop()
        for child, ppid in parent_map.items():
            if ppid == parent and child not in seen:
                seen.add(child)
                out.append(child)
                frontier.append(child)
    return out


def live_descendants(pid: int) -> list[int]:
    alive = []
    for child in descendants_of(pid):
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, child)
        if not handle:
            continue
        try:
            if is_process_alive(handle):
                alive.append(child)
        finally:
            kernel32.CloseHandle(handle)
    return alive


def open_executable_pinned(path: str):
    """Open the executable with FILE_SHARE_READ only (deny write/delete)."""
    desired = GENERIC_READ
    share = FILE_SHARE_READ
    handle = kernel32.CreateFileW(path, desired, share, None, OPEN_EXISTING,
                                  FILE_ATTRIBUTE_NORMAL, None)
    if handle == INVALID_HANDLE_VALUE:
        raise _win_error("CreateFileW(executable)")
    return handle


DISABLE_MAX_PRIVILEGE = 0x1
LUA_TOKEN = 0x4
WRITE_RESTRICTED = 0x8
SE_GROUP_INTEGRITY = 0x00000020
TOKEN_INTEGRITY_LEVEL = 25


def create_restricted_token(*, low_integrity: bool = True) -> tuple[HANDLE, dict]:
    current = kernel32.GetCurrentProcess()
    base_token = HANDLE()
    if not kernel32.OpenProcessToken(
            current, TOKEN_QUERY | TOKEN_DUPLICATE | TOKEN_ASSIGN_PRIMARY
            | TOKEN_ADJUST_DEFAULT, ctypes.byref(base_token)):
        raise _win_error("OpenProcessToken(restricted base)")
    new_token = HANDLE()
    try:
        flags = DISABLE_MAX_PRIVILEGE | LUA_TOKEN | WRITE_RESTRICTED
        if not advapi32.CreateRestrictedToken(
                base_token, flags, 0, None, 0, None, 0, None,
                ctypes.byref(new_token)):
            raise _win_error("CreateRestrictedToken")
        info = measure_token(new_token)
        integrity_set = False
        integrity_error = None
        if low_integrity:
            sid = string_to_sid("S-1-16-4096")
            try:
                sid_len = int(advapi32.GetLengthSid(sid))
                size = ctypes.sizeof(TOKEN_MANDATORY_LABEL) + sid_len
                label_buf = ctypes.create_string_buffer(size)
                label = ctypes.cast(label_buf, ctypes.POINTER(TOKEN_MANDATORY_LABEL)).contents
                label.Label.Attributes = SE_GROUP_INTEGRITY
                sid_field = ctypes.addressof(label_buf) + ctypes.sizeof(TOKEN_MANDATORY_LABEL)
                label.Label.Sid = ctypes.c_void_p(sid_field)
                ctypes.memmove(sid_field, sid, sid_len)
                if advapi32.SetTokenInformation(
                        new_token, TOKEN_INTEGRITY_LEVEL, label_buf, size):
                    integrity_set = True
                    info = measure_token(new_token)
                else:
                    integrity_error = str(_win_error("SetTokenInformation(integrity)"))
            finally:
                kernel32.LocalFree(sid)
        info["integrity_set"] = integrity_set
        info["integrity_error"] = integrity_error
        info["restriction_flags"] = flags
        return new_token, info
    except BaseException:
        if new_token:
            kernel32.CloseHandle(new_token)
        raise
    finally:
        kernel32.CloseHandle(base_token)


def logon_user(username: str, password: str, domain: str | None = None) -> HANDLE:
    LOGON32_LOGON_BATCH = 4
    LOGON32_PROVIDER_DEFAULT = 0
    token = HANDLE()
    if not advapi32.LogonUserW(username, domain or None, password,
                               LOGON32_LOGON_BATCH, LOGON32_PROVIDER_DEFAULT,
                               ctypes.byref(token)):
        raise _win_error("LogonUserW")
    return token


def read_handle_all(handle: HANDLE, limit: int) -> bytes:
    chunks = []
    size = 0
    buf = ctypes.create_string_buffer(65536)
    read = DWORD(0)
    while size < limit:
        if not kernel32.ReadFile(handle, buf, min(65536, limit - size),
                                 ctypes.byref(read), None):
            break
        if read.value == 0:
            break
        chunks.append(buf.raw[:read.value])
        size += read.value
    return b"".join(chunks)


kernel32.ReadFile.argtypes = [HANDLE, LPVOID, DWORD, ctypes.POINTER(DWORD), LPVOID]
kernel32.ReadFile.restype = BOOL


def duplicate_handle_inheritable(handle: HANDLE) -> HANDLE:
    # Handles from CreatePipe already have the inherit bit when requested.
    return handle


def build_environment_block(pairs: Iterable[str]) -> bytes:
    encoded = [pair.encode("utf-16-le") + b"\x00\x00" for pair in pairs]
    return b"".join(encoded) + b"\x00\x00"


def command_line(argv: Iterable[str]) -> str:
    return subprocess.list2cmdline(list(argv))


@dataclass
class WinSpawn:
    process: HANDLE
    thread: HANDLE
    job: HANDLE
    pid: int
    creation_ticks: int
    process_start_time_utc: str
    identity: dict
    image_path: str
    job_flags: int
    job_active_limit: int
    job_kill_on_close: bool
    stdout_read: HANDLE
    stderr_read: HANDLE


def create_process(
    *,
    argv: list[str],
    env_pairs: list[str],
    cwd: str,
    stdout_path: str,
    stderr_path: str,
    job_kill_on_close: bool,
    active_limit: int = 16,
    token: HANDLE | None = None,
    executable_handle: HANDLE | None = None,
) -> tuple[WinSpawn | None, dict]:
    """Create a suspended child, assign the Job, measure it, then resume.

    Returns ``(WinSpawn, detail)`` or ``(None, {"code":..., "stage":...})``.
    On any pre-resume failure the suspended child is terminated, so no user code
    ever runs.
    """
    detail: dict = {"stage": "INIT"}
    process = HANDLE()
    thread = HANDLE()
    job = HANDLE()
    out_file = HANDLE()
    err_file = HANDLE()
    nul = HANDLE()

    def fail(code: str, exc: Exception | None = None) -> tuple[None, dict]:
        detail.update({"code": code, "error": str(exc) if exc else None})
        try:
            if job:
                try:
                    terminate_job(job, 2)
                except OSError:
                    pass
            if thread:
                kernel32.CloseHandle(thread)
            if process:
                if is_process_alive(process):
                    kernel32.TerminateProcess(process, 2)
                kernel32.CloseHandle(process)
        finally:
            for handle in (out_file, err_file, nul):
                if handle:
                    kernel32.CloseHandle(handle)
            if job:
                kernel32.CloseHandle(job)
        return None, detail

    try:
        sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), None, True)
        # Direct file handles (not anonymous pipes) keep child output valid even
        # if the Host process dies: the child owns a duplicate of each handle.
        out_file = kernel32.CreateFileW(
            stdout_path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
            ctypes.byref(sa), CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, None)
        if out_file == INVALID_HANDLE_VALUE:
            raise _win_error("CreateFileW(stdout)")
        err_file = kernel32.CreateFileW(
            stderr_path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
            ctypes.byref(sa), CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, None)
        if err_file == INVALID_HANDLE_VALUE:
            raise _win_error("CreateFileW(stderr)")
        nul = kernel32.CreateFileW("NUL", GENERIC_READ,
                                   FILE_SHARE_READ | FILE_SHARE_WRITE, ctypes.byref(sa),
                                   OPEN_EXISTING, 0, None)
        if nul == INVALID_HANDLE_VALUE:
            raise _win_error("CreateFileW(NUL)")
        startup = STARTUPINFOW()
        startup.cb = ctypes.sizeof(STARTUPINFOW)
        startup.dwFlags = STARTF_USESTDHANDLES
        startup.hStdInput = nul
        startup.hStdOutput = out_file
        startup.hStdError = err_file
        pinfo = PROCESS_INFORMATION()
        cmd = ctypes.create_unicode_buffer(command_line(argv))
        env_block = build_environment_block(env_pairs)
        env_buf = ctypes.create_string_buffer(env_block)
        flags = CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW
        detail["stage"] = "CREATE_PROCESS"
        if token is None:
            ok = kernel32.CreateProcessW(
                argv[0], cmd, None, None, True, flags, env_buf, cwd,
                ctypes.byref(startup), ctypes.byref(pinfo))
        else:
            ok = advapi32.CreateProcessAsUserW(
                token, argv[0], cmd, None, None, True, flags, env_buf, cwd,
                ctypes.byref(startup), ctypes.byref(pinfo))
        if not ok:
            raise _win_error("CreateProcess")
        process, thread = pinfo.hProcess, pinfo.hThread
        # Parent no longer needs the child's stdio handles.
        kernel32.CloseHandle(out_file); out_file = HANDLE()
        kernel32.CloseHandle(err_file); err_file = HANDLE()
        kernel32.CloseHandle(nul); nul = HANDLE()
        detail["pid"] = int(pinfo.dwProcessId)
        detail["stage"] = "CREATE_JOB"
        job, job_flags = create_job(kill_on_close=job_kill_on_close,
                                    active_limit=active_limit)
        detail["stage"] = "ASSIGN_JOB"
        assign_process_to_job(job, process)
        detail["stage"] = "MEASURE"
        measured = measure_process(process)
        detail.update({
            "executor_token_sid": measured["sid"],
            "executor_integrity_level": measured["integrity"],
            "executor_restricted_sid_count": measured["restricted_sid_count"],
            "process_creation_filetime": measured["creation_ticks"],
            "image_path": measured["image_path"],
        })
        detail["stage"] = "RESUME"
        thread_result = kernel32.ResumeThread(thread)
        if thread_result == 0xFFFFFFFF:
            raise _win_error("ResumeThread")
        kernel32.CloseHandle(thread); thread = HANDLE()
        spawn = WinSpawn(
            process=process, thread=HANDLE(), job=job,
            pid=measured["pid"], creation_ticks=measured["creation_ticks"],
            process_start_time_utc=measured["process_start_time_utc"],
            identity=measured, image_path=measured["image_path"],
            job_flags=job_flags, job_active_limit=active_limit,
            job_kill_on_close=job_kill_on_close,
            stdout_read=HANDLE(), stderr_read=HANDLE(),
        )
        detail["stage"] = "SPAWNED"
        return spawn, detail
    except OSError as exc:
        return fail("SPAWN_FAILED", exc)
    except Exception as exc:  # pragma: no cover - defensive
        return fail("SPAWN_FAILED", exc)


class PipeReader(threading.Thread):
    def __init__(self, handle: HANDLE, path: str, limit: int):
        super().__init__(daemon=True)
        self.handle = handle
        self.path = path
        self.limit = limit
        self.bytes_written = 0
        self.truncated = False
        self.error = None

    def run(self):
        try:
            import msvcrt
            fd = msvcrt.open_osfhandle(int(self.handle.value),
                                       os.O_RDONLY | os.O_BINARY)
        except Exception as exc:  # pragma: no cover
            self.error = str(exc)
            return
        self.handle = HANDLE()  # ownership transferred to fd
        try:
            with os.fdopen(fd, "rb") as source, open(self.path, "wb") as sink:
                while True:
                    chunk = source.read(65536)
                    if not chunk:
                        break
                    if self.bytes_written + len(chunk) > self.limit:
                        allowed = max(0, self.limit - self.bytes_written)
                        if allowed:
                            sink.write(chunk[:allowed])
                            self.bytes_written += allowed
                        self.truncated = True
                        continue
                    sink.write(chunk)
                    self.bytes_written += len(chunk)
        except Exception as exc:  # pragma: no cover
            self.error = str(exc)
