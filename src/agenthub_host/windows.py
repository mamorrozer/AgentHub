"""Read-only Windows measurements and a fail-closed production launch boundary.

No accounts, ACLs, profiles, services, firewall rules or privileges are changed.
Anonymous Job configuration is a lifecycle probe, never sandbox evidence.
Native suspended AppContainer preparation is implemented. Production resume
remains unavailable until live file/network canary qualification is implemented;
an unverified profile or same-user token never authorizes execution.
"""
from __future__ import annotations

import copy
import ctypes
import hashlib
import importlib.util
import os
import re
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path


class WindowsHostBlocked(RuntimeError):
    def __init__(self, code: str, detail=None):
        self.code = code
        self.detail = detail
        super().__init__(code)


_NATIVE_MODULE = None
_NATIVE_MODULE_LOCK = threading.RLock()


def _native():
    global _NATIVE_MODULE
    if os.name != "nt":
        raise WindowsHostBlocked("WINDOWS_REQUIRED")
    with _NATIVE_MODULE_LOCK:
        if _NATIVE_MODULE is None:
            # Other suites legitimately import a separate installed package
            # named client_integration. Load this standalone vendored file by
            # its fixed application-relative path, never through sys.path or
            # that unrelated package's namespace. No sys.path entries change.
            _repo_root = Path(__file__).resolve().parents[2]
            _ci_root = _repo_root / "adapters" / "client_integration"
            if not _ci_root.is_dir():
                _ci_root = _repo_root / "client_integration"
            path = (_ci_root /
                    "vendor" / "task27_src" / "launch_broker" / "backends" / "winapi.py")
            if not path.is_file():
                raise WindowsHostBlocked("VENDORED_WINDOWS_API_MISSING")
            name = "_agenthub_host_native_winapi_" + hashlib.sha256(
                os.path.normcase(str(path)).encode("utf-8")).hexdigest()
            if name in sys.modules:
                raise WindowsHostBlocked("NATIVE_MODULE_NAMESPACE_CONFLICT")
            spec = importlib.util.spec_from_file_location(name, path)
            if spec is None or spec.loader is None:
                raise WindowsHostBlocked("VENDORED_WINDOWS_API_LOAD_FAILED")
            module = importlib.util.module_from_spec(spec)
            # dataclasses resolves its defining module during execution.
            sys.modules[name] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                if sys.modules.get(name) is module:
                    del sys.modules[name]
                raise
            _NATIVE_MODULE = module
        return _NATIVE_MODULE


def _error(operation):
    code = ctypes.get_last_error()
    return ctypes.WinError(code, f"{operation}: {ctypes.FormatError(code)}")


def _token_buffer(token, info_class):
    native = _native()
    size = wintypes.DWORD()
    native.advapi32.GetTokenInformation(token, info_class, None, 0, ctypes.byref(size))
    if ctypes.get_last_error() != 122 or not size.value:
        raise _error(f"GetTokenInformation({info_class}) size")
    buffer = ctypes.create_string_buffer(size.value)
    if not native.advapi32.GetTokenInformation(token, info_class, buffer,
                                               size.value, ctypes.byref(size)):
        raise _error(f"GetTokenInformation({info_class})")
    return buffer


def _dword(token, info_class):
    value, size = wintypes.DWORD(), wintypes.DWORD()
    if not _native().advapi32.GetTokenInformation(token, info_class,
            ctypes.byref(value), ctypes.sizeof(value), ctypes.byref(size)):
        raise _error(f"GetTokenInformation({info_class})")
    return value.value


def _groups(token, info_class):
    native = _native()
    buffer = _token_buffer(token, info_class)
    count = wintypes.DWORD.from_buffer(buffer).value
    offset = native.TOKEN_GROUPS.Groups.offset
    width = ctypes.sizeof(native.SID_AND_ATTRIBUTES)
    if count > 4096 or offset + count * width > ctypes.sizeof(buffer):
        raise WindowsHostBlocked("INVALID_TOKEN_GROUP_BUFFER")
    result = []
    for index in range(count):
        entry = native.SID_AND_ATTRIBUTES.from_buffer(buffer, offset + index * width)
        result.append({"sid": native.sid_to_string(entry.Sid),
                       "attributes": int(entry.Attributes)})
    return result


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _LUID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Luid", _LUID), ("Attributes", wintypes.DWORD)]


class _TOKEN_PRIVILEGES(ctypes.Structure):
    _fields_ = [("PrivilegeCount", wintypes.DWORD),
                ("Privileges", _LUID_AND_ATTRIBUTES * 1)]


def _privileges(token):
    buffer = _token_buffer(token, 3)
    count = wintypes.DWORD.from_buffer(buffer).value
    offset = _TOKEN_PRIVILEGES.Privileges.offset
    width = ctypes.sizeof(_LUID_AND_ATTRIBUTES)
    if count > 4096 or offset + count * width > ctypes.sizeof(buffer):
        raise WindowsHostBlocked("INVALID_TOKEN_PRIVILEGE_BUFFER")
    return [{"luid": (entry.Luid.HighPart << 32) | entry.Luid.LowPart,
             "attributes": int(entry.Attributes),
             "enabled": bool(entry.Attributes & 2)}
            for entry in (_LUID_AND_ATTRIBUTES.from_buffer(buffer, offset + i * width)
                          for i in range(count))]


def measure_token(token_handle) -> dict:
    """Query caller-supplied token without taking ownership; errors never become defaults."""
    native = _native()
    user_buffer = _token_buffer(token_handle, 1)
    user = native.TOKEN_USER.from_buffer(user_buffer)
    sid = native.sid_to_string(user.User.Sid)
    label_buffer = _token_buffer(token_handle, 25)
    label = native.TOKEN_MANDATORY_LABEL.from_buffer(label_buffer)
    integrity_sid = native.sid_to_string(label.Label.Sid)
    rid = int(integrity_sid.rsplit("-", 1)[1])
    token_type = _dword(token_handle, 8)
    if token_type not in (1, 2):
        raise WindowsHostBlocked("UNKNOWN_TOKEN_TYPE")
    restricted = _groups(token_handle, 11)
    appcontainer = bool(_dword(token_handle, 29))
    app_buffer = _token_buffer(token_handle, 31)
    app_sid = ctypes.c_void_p.from_buffer(app_buffer).value
    if appcontainer and not app_sid:
        raise WindowsHostBlocked("APPCONTAINER_SID_MISSING")
    return {
        "sid": sid,
        "token_type": "PRIMARY" if token_type == 1 else "IMPERSONATION",
        "session_id": _dword(token_handle, 12),
        "integrity": native.INTEGRITY_NAMES.get(rid, f"RID_{rid}"),
        "integrity_sid": integrity_sid,
        "integrity_rid": rid,
        "elevated": bool(_dword(token_handle, 20)),
        "elevation_type": _dword(token_handle, 18),
        "appcontainer": appcontainer,
        "appcontainer_sid": native.sid_to_string(app_sid) if app_sid else None,
        "capabilities": _groups(token_handle, 30),
        "groups": _groups(token_handle, 2),
        "restricted_sids": restricted,
        "restricted_sid_count": len(restricted),
        "privileges": _privileges(token_handle),
        "measurement_source": "WINDOWS_TOKEN_HANDLE",
    }


def measure_process(pid: int, *, expected_creation_filetime: int | None = None) -> dict:
    """Measure identity and creation time using one open process handle (PID reuse safe)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or pid > 0xFFFFFFFF:
        raise ValueError("pid must be a positive DWORD")
    native = _native()
    process = native.kernel32.OpenProcess(native.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        raise _error("OpenProcess")
    token = native.HANDLE()
    try:
        creation, exit_time, kernel, user = (native.FILETIME() for _ in range(4))
        if not native.kernel32.GetProcessTimes(process, ctypes.byref(creation),
                ctypes.byref(exit_time), ctypes.byref(kernel), ctypes.byref(user)):
            raise _error("GetProcessTimes")
        ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
        if expected_creation_filetime is not None and ticks != expected_creation_filetime:
            raise WindowsHostBlocked("PROCESS_CREATION_TIME_MISMATCH")
        size = wintypes.DWORD(32768)
        image = ctypes.create_unicode_buffer(size.value)
        if not native.kernel32.QueryFullProcessImageNameW(process, 0, image, ctypes.byref(size)):
            raise _error("QueryFullProcessImageNameW")
        if not native.kernel32.OpenProcessToken(process, native.TOKEN_QUERY, ctypes.byref(token)):
            raise _error("OpenProcessToken")
        result = measure_token(token)
        result.update(pid=pid, creation_ticks=int(ticks),
                      process_start_time_utc=native.filetime_to_utc(ticks),
                      image_path=image.value,
                      exit_code=native.get_exit_code(process),
                      measurement_source="WINDOWS_PROCESS_TOKEN")
        return result
    finally:
        if token:
            native.kernel32.CloseHandle(token)
        native.kernel32.CloseHandle(process)


def measure_current_process() -> dict:
    return measure_process(os.getpid())


class _SERVICE_STATUS_PROCESS(ctypes.Structure):
    _fields_ = [(name, wintypes.DWORD) for name in (
        "service_type", "state", "controls_accepted", "win32_exit_code",
        "service_specific_exit_code", "checkpoint", "wait_hint", "pid", "flags")]


class _QUERY_SERVICE_CONFIG(ctypes.Structure):
    _fields_ = [("service_type", wintypes.DWORD), ("start_type", wintypes.DWORD),
                ("error_control", wintypes.DWORD), ("binary_path", wintypes.LPWSTR),
                ("load_order_group", wintypes.LPWSTR), ("tag_id", wintypes.DWORD),
                ("dependencies", ctypes.c_void_p), ("service_account", wintypes.LPWSTR),
                ("display_name", wintypes.LPWSTR)]


class _SC_ACTION(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("delay_ms", wintypes.DWORD)]


class _SERVICE_FAILURE_ACTIONS(ctypes.Structure):
    _fields_ = [("reset_period_seconds", wintypes.DWORD),
                ("reboot_message", wintypes.LPWSTR), ("command", wintypes.LPWSTR),
                ("action_count", wintypes.DWORD), ("actions", ctypes.POINTER(_SC_ACTION))]


def _scm_api():
    api = _native().advapi32
    api.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    api.OpenSCManagerW.restype = wintypes.HANDLE
    api.OpenServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
    api.OpenServiceW.restype = wintypes.HANDLE
    api.CloseServiceHandle.argtypes = [wintypes.HANDLE]
    api.CloseServiceHandle.restype = wintypes.BOOL
    api.QueryServiceStatusEx.argtypes = [wintypes.HANDLE, ctypes.c_int,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.QueryServiceStatusEx.restype = wintypes.BOOL
    api.QueryServiceConfigW.argtypes = [wintypes.HANDLE, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.QueryServiceConfigW.restype = wintypes.BOOL
    api.QueryServiceConfig2W.argtypes = [wintypes.HANDLE, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.QueryServiceConfig2W.restype = wintypes.BOOL
    return api


def _query_service_buffer(api, service, info_class=None):
    size = wintypes.DWORD()
    def query(buffer, length):
        if info_class is None:
            return api.QueryServiceConfigW(service, buffer, length, ctypes.byref(size))
        return api.QueryServiceConfig2W(service, info_class, buffer, length, ctypes.byref(size))
    query(None, 0)
    if ctypes.get_last_error() != 122 or not size.value:
        raise _error("QueryServiceConfig size")
    buffer = ctypes.create_string_buffer(size.value)
    if not query(buffer, size.value):
        raise _error("QueryServiceConfig")
    return buffer


def measure_service(service_name: str, *, expected_pid: int | None = None) -> dict:
    """Read SCM configuration/status; no service is installed, started or configured.

    Process-token access can be denied for another service account. That error is
    retained explicitly; it must block any caller requiring full identity proof.
    """
    if not isinstance(service_name, str) or not service_name or "\0" in service_name:
        raise ValueError("service_name must be a nonempty service name")
    api = _scm_api()
    manager = api.OpenSCManagerW(None, None, 1)  # SC_MANAGER_CONNECT
    if not manager:
        raise _error("OpenSCManagerW")
    service = None
    try:
        service = api.OpenServiceW(manager, service_name, 1 | 4)  # QUERY_CONFIG | QUERY_STATUS
        if not service:
            raise _error("OpenServiceW")
        def status():
            value, size = _SERVICE_STATUS_PROCESS(), wintypes.DWORD()
            if not api.QueryServiceStatusEx(service, 0, ctypes.byref(value),
                    ctypes.sizeof(value), ctypes.byref(size)):
                raise _error("QueryServiceStatusEx")
            return value
        before = status()
        config_buffer = _query_service_buffer(api, service)
        config = _QUERY_SERVICE_CONFIG.from_buffer(config_buffer)
        actions_buffer = _query_service_buffer(api, service, 2)
        actions = _SERVICE_FAILURE_ACTIONS.from_buffer(actions_buffer)
        flag_buffer = _query_service_buffer(api, service, 4)
        if actions.action_count > 1024:
            raise WindowsHostBlocked("INVALID_SERVICE_RECOVERY_ACTIONS")
        process, process_error = None, None
        if before.pid and before.state == 4:
            try:
                process = measure_process(int(before.pid))
            except OSError as exc:
                process_error = {"winerror": getattr(exc, "winerror", exc.errno),
                                 "message": str(exc)}
        after = status()
        stable = before.pid == after.pid and before.state == after.state
        current = measure_current_process()
        matches = bool(stable and before.state == 4 and process and
                       process["pid"] == current["pid"] and
                       process["creation_ticks"] == current["creation_ticks"])
        expected = os.getpid() if expected_pid is None else expected_pid
        return {
            "service_name": service_name, "state": int(after.state),
            "pid": int(after.pid), "service_type": int(config.service_type),
            "start_type": int(config.start_type), "binary_path": config.binary_path,
            "service_account": config.service_account, "display_name": config.display_name,
            "recovery_reset_period_seconds": int(actions.reset_period_seconds),
            "recovery_actions": [{"type": int(actions.actions[i].type),
                                  "delay_ms": int(actions.actions[i].delay_ms)}
                                 for i in range(actions.action_count)],
            "recovery_command": actions.command,
            "failure_actions_on_non_crash": bool(wintypes.DWORD.from_buffer(flag_buffer).value),
            "status_stable_during_measurement": stable,
            "expected_pid": expected,
            "matches_expected_pid": bool(stable and after.state == 4 and after.pid == expected),
            "matches_current_process": matches,
            "process": process, "process_measurement_error": process_error,
            "measurement_source": "WINDOWS_SCM_READ_ONLY",
        }
    finally:
        if service:
            api.CloseServiceHandle(service)
        api.CloseServiceHandle(manager)


def probe_job_lifecycle() -> dict:
    """Create/query/close an empty anonymous Job; proves configuration only."""
    native = _native()
    job, _ = native.create_job(kill_on_close=True)
    try:
        info = native.JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        size = wintypes.DWORD()
        if not native.kernel32.QueryInformationJobObject(job, 9, ctypes.byref(info),
                ctypes.sizeof(info), ctypes.byref(size)):
            raise _error("QueryInformationJobObject")
        return {"status": "MEASURED", "measurement_source": "WINDOWS_JOB_QUERY",
                "limit_flags": int(info.BasicLimitInformation.LimitFlags),
                "active_process_limit": int(info.BasicLimitInformation.ActiveProcessLimit),
                "is_sandbox": False, "filesystem_boundary": "NOT_VERIFIED",
                "network_boundary": "NOT_VERIFIED", "process_cleanup_test": "NOT_RUN"}
    finally:
        native.kernel32.CloseHandle(job)


def _launch_api():
    native = _native()
    kernel = native.kernel32
    kernel.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)]
    kernel.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    kernel.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD,
        ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_size_t)]
    kernel.UpdateProcThreadAttribute.restype = wintypes.BOOL
    kernel.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    kernel.DeleteProcThreadAttributeList.restype = None
    kernel.GetHandleInformation.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetHandleInformation.restype = wintypes.BOOL
    kernel.SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
    kernel.SetHandleInformation.restype = wintypes.BOOL
    kernel.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE),
        ctypes.c_void_p, wintypes.DWORD]
    kernel.CreatePipe.restype = wintypes.BOOL
    kernel.PeekNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)]
    kernel.PeekNamedPipe.restype = wintypes.BOOL
    kernel.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel.ResumeThread.restype = wintypes.DWORD
    kernel.DuplicateHandle.argtypes = [wintypes.HANDLE, wintypes.HANDLE,
        wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
        wintypes.BOOL, wintypes.DWORD]
    kernel.DuplicateHandle.restype = wintypes.BOOL
    kernel.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    kernel.ReadFile.restype = wintypes.BOOL
    native.advapi32.FreeSid.argtypes = [ctypes.c_void_p]
    native.advapi32.FreeSid.restype = ctypes.c_void_p
    return native


def derive_appcontainer_sid(profile_name: str) -> str:
    """Derive an existing profile's SID; this does NOT establish profile existence."""
    if not isinstance(profile_name, str) or not re.fullmatch(r"[-_. A-Za-z0-9]{1,64}", profile_name):
        raise WindowsHostBlocked("APPCONTAINER_PROFILE_NAME_INVALID")
    native = _launch_api()
    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [wintypes.LPCWSTR,
        ctypes.POINTER(ctypes.c_void_p)]
    userenv.DeriveAppContainerSidFromAppContainerName.restype = wintypes.LONG
    sid = ctypes.c_void_p()
    status = userenv.DeriveAppContainerSidFromAppContainerName(profile_name, ctypes.byref(sid))
    if status < 0:
        raise WindowsHostBlocked("APPCONTAINER_SID_DERIVATION_FAILED", {"hresult": status})
    try:
        return native.sid_to_string(sid.value)
    finally:
        if sid:
            native.advapi32.FreeSid(sid)


class _SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [("AppContainerSid", ctypes.c_void_p),
                ("Capabilities", ctypes.c_void_p), ("CapabilityCount", wintypes.DWORD),
                ("Reserved", wintypes.DWORD)]


class _PIPE_SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD),
                ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", wintypes.BOOL)]


def _create_output_pipes():
    """Create host-owned stdout/stderr pipes; only write ends are inheritable."""
    native = _launch_api()
    sa = _PIPE_SECURITY_ATTRIBUTES(ctypes.sizeof(_PIPE_SECURITY_ATTRIBUTES), None, True)
    handles = []
    try:
        for _ in range(2):
            read_h, write_h = native.HANDLE(), native.HANDLE()
            if not native.kernel32.CreatePipe(ctypes.byref(read_h), ctypes.byref(write_h), ctypes.byref(sa), 0):
                raise _error("CreatePipe")
            handles.extend([read_h, write_h])
            if not native.kernel32.SetHandleInformation(read_h, 1, 0):
                raise _error("SetHandleInformation(pipe read)")
        return handles[0], handles[1], handles[2], handles[3]
    except BaseException:
        for h in handles:
            if h:
                native.kernel32.CloseHandle(h)
        raise


class _StartupAttributes:
    """Native allocation lifetime extends through CreateProcessAsUserW.

    Zero capability SIDs and an explicit inherited-handle allowlist (empty by
    default, or only host-owned stdout/stderr write ends). JOB_LIST binds
    the process atomically at creation, including the parent-crash window before
    a later AssignProcessToJobObject call could have run (Windows 10+ required).
    """
    def __init__(self, appcontainer_sid, job, *, inherited_handles=()):
        self.native = _launch_api()
        self.pointer = None
        self.sid = None
        self.security = None
        self.jobs = (wintypes.HANDLE * 1)(job)
        self.inherited = (wintypes.HANDLE * len(inherited_handles))(*inherited_handles) if inherited_handles else None
        self.sid = self.native.string_to_sid(appcontainer_sid)
        attr_count = 3 if self.inherited is not None else 2
        try:
            size = ctypes.c_size_t()
            self.native.kernel32.InitializeProcThreadAttributeList(None, attr_count, 0, ctypes.byref(size))
            if ctypes.get_last_error() != 122 or not size.value:
                raise _error("InitializeProcThreadAttributeList size")
            self.buffer = ctypes.create_string_buffer(size.value)
            if not self.native.kernel32.InitializeProcThreadAttributeList(
                    self.buffer, attr_count, 0, ctypes.byref(size)):
                raise _error("InitializeProcThreadAttributeList")
            self.pointer = ctypes.cast(self.buffer, ctypes.c_void_p)
            self.security = _SECURITY_CAPABILITIES(self.sid, None, 0, 0)
            updates = [(0x20009, self.security), (0x2000D, self.jobs)]
            if self.inherited is not None:
                updates.append((0x20002, self.inherited))
            for attribute, value in updates:
                if not self.native.kernel32.UpdateProcThreadAttribute(
                        self.pointer, 0, attribute, ctypes.byref(value),
                        ctypes.sizeof(value), None, None):
                    raise _error("UpdateProcThreadAttribute")
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.pointer:
            self.native.kernel32.DeleteProcThreadAttributeList(self.pointer)
            self.pointer = None
        if self.sid:
            self.native.kernel32.LocalFree(self.sid)
            self.sid = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def _measure_process_handle(process, expected_pid=None):
    """Measure a known handle without reopening by PID (suspended child DACL safe)."""
    native = _native()
    # Existing helper's permissive token defaults are replaced with strict reads.
    result = native.measure_process(process)
    token = native.HANDLE()
    if not native.kernel32.OpenProcessToken(process, native.TOKEN_QUERY, ctypes.byref(token)):
        raise _error("OpenProcessToken(suspended child)")
    try:
        result.update(measure_token(token))
    finally:
        native.kernel32.CloseHandle(token)
    if expected_pid is not None and result["pid"] != expected_pid:
        raise WindowsHostBlocked("CHILD_PID_MISMATCH")
    result["measurement_source"] = "WINDOWS_PROCESS_TOKEN"
    return result


class _SuspendedControl:
    """Own process/thread/Job/pinned-image handles; never accepts caller identity claims."""
    def __init__(self, process_info, job, observation, *, launch_id, pinned=None,
                 stdout_read=None, stderr_read=None, output_max_bytes=262144):
        self._native = _native()
        self._process = process_info.hProcess
        self._thread = process_info.hThread
        self._job = job
        self._pinned = pinned
        self._stdout_read = stdout_read
        self._stderr_read = stderr_read
        self._output_max_bytes = int(output_max_bytes)
        self.pid = int(process_info.dwProcessId)
        self.launch_id = launch_id
        self._observation = copy.deepcopy(observation)
        # FILETIME is larger than JSON's interoperable integer range. Preserve
        # its exact value for signed cross-language observations as decimal text.
        if "creation_ticks" in self._observation:
            self._observation["creation_ticks"] = str(self._observation["creation_ticks"])
        self._lock = threading.RLock()
        self._state = "SUSPENDED"
        self._closed = False
        self._last_poll = None
        self._collected_output = None

    @property
    def observation(self):
        return copy.deepcopy(self._observation)

    def _assert_isolation_invariants(self):
        obs = self._observation
        if (obs.get("appcontainer") is not True
                or obs.get("capabilities") != []
                or not obs.get("appcontainer_sid")
                or not obs.get("profile_name")
                or not obs.get("host_sid")
                or obs.get("sid") == obs.get("host_sid")):
            raise WindowsHostBlocked("SUSPENDED_CHILD_ISOLATION_MISMATCH")

    def _do_resume(self):
        try:
            prev = self._native.kernel32.ResumeThread(self._thread)
            if prev == 0xFFFFFFFF:
                raise WindowsHostBlocked("RESUME_THREAD_FAILED")
            # ResumeThread returns the previous suspend count. Exactly one means
            # this call transitioned the process from suspended to runnable.
            # Zero means it was already runnable; >1 means it remains suspended.
            if prev != 1:
                raise WindowsHostBlocked(
                    "RESUME_THREAD_SUSPEND_COUNT_MISMATCH",
                    {"previous_suspend_count": int(prev)},
                )
            measured = _measure_process_handle(self._process, self.pid)
            inside = wintypes.BOOL()
            if not self._native.kernel32.IsProcessInJob(
                self._process, self._job, ctypes.byref(inside)
            ):
                raise _error("IsProcessInJob(post-resume)")
            expected = self._observation
            identity_matches = (
                measured.get("pid") == self.pid
                and str(measured.get("creation_ticks")) == expected.get("creation_ticks")
                and measured.get("sid") == expected.get("sid")
                and os.path.normcase(os.path.realpath(measured.get("image_path", "")))
                    == os.path.normcase(os.path.realpath(expected.get("image_path", "")))
                and measured.get("appcontainer") is True
                and measured.get("appcontainer_sid") == expected.get("appcontainer_sid")
                and measured.get("capabilities") == []
                and measured.get("elevated") is False
                and measured.get("integrity_rid", 0x7FFFFFFF) <= 0x1000
                and inside.value != 0
            )
            if not identity_matches:
                raise WindowsHostBlocked("SUSPENDED_CHILD_ISOLATION_MISMATCH")
        except BaseException as exc:
            try:
                cleanup = self.cancel("POST_RESUME_IDENTITY_FAILURE")
                if cleanup.get("process_exited") is not True or cleanup.get("tree_empty") is not True:
                    raise WindowsHostBlocked("JOB_CLEANUP_NOT_CONFIRMED")
            except BaseException as cleanup_exc:
                raise WindowsHostBlocked("POST_RESUME_CLEANUP_FAILED", {
                    "identity_error": getattr(exc, "code", type(exc).__name__),
                    "cleanup_error": getattr(cleanup_exc, "code", type(cleanup_exc).__name__),
                }) from cleanup_exc
            if isinstance(exc, WindowsHostBlocked):
                raise
            raise WindowsHostBlocked("POST_RESUME_IDENTITY_UNMEASURED", str(exc)) from exc
        self._state = "RUNNING"
        self._observation["process_state"] = "RUNNING"
        self._observation["started"] = True
        return self.observation

    def resume_canary_probe(self):
        """Resume only when called by the locked internal Canary qualifier."""
        caller = sys._getframe(1)
        if (caller.f_globals.get("__name__") != "agenthub_host.canaries"
                or caller.f_code.co_qualname != "IsolationCanaryQualifier._run_probes"):
            raise WindowsHostBlocked("CANARY_PROBE_RESUME_INTERNAL_ONLY")
        with self._lock:
            if self._closed or self._state != "SUSPENDED":
                raise WindowsHostBlocked("PROCESS_NOT_SUSPENDED")
            self._assert_isolation_invariants()
            return self._do_resume()

    def resume(self, *, fact_envelope=None, catalogue=None, journal=None, now=None,
               canary_proof=None, host_instance=None, security_policy=None,
               expected_scope=None, executor_token_handle=None,
               expected_qualification_id=None):
        """Verify durable signed permit and signed canary qualification before resuming."""
        with self._lock:
            if self._closed or self._state != "SUSPENDED":
                raise WindowsHostBlocked("PROCESS_NOT_SUSPENDED")
            if not isinstance(host_instance, str) or not host_instance:
                raise WindowsHostBlocked("HOST_INSTANCE_REQUIRED")
            if fact_envelope is None or catalogue is None or journal is None:
                raise WindowsHostBlocked("RESUME_PERMIT_REQUIRED")
            from .keys import KeyPurpose, verify_envelope
            from .protocol import digest
            from .security_policy import CanaryQualificationGate, DeploymentSecurityPolicy, VerificationScope
            from .state import ReplayJournal
            if not isinstance(journal, ReplayJournal):
                raise WindowsHostBlocked("DURABLE_JOURNAL_REQUIRED")
            payload = verify_envelope(fact_envelope, catalogue,
                expected_purpose=KeyPurpose.HOST, expected_operation="resume-permit", now=now,
                max_lifetime=120)
            fields = {"schema", "launch_id", "grant_id", "request_sha256",
                      "policy_sha256", "security_policy_sha256", "scope_sha256",
                      "qualification_id", "canary_proof_sha256", "host_instance", "observation"}
            if (set(payload) != fields or payload["schema"] != "agenthub.production-resume-permit/1"
                    or payload["launch_id"] != self.launch_id
                    or payload["host_instance"] != host_instance
                    or payload["observation"] != self._observation
                    or not isinstance(payload["grant_id"], str) or not payload["grant_id"]
                    or any(not isinstance(payload[name], str) or not re.fullmatch("[0-9a-f]{64}", payload[name])
                           for name in ("request_sha256", "policy_sha256"))):
                raise WindowsHostBlocked("RESUME_PERMIT_BINDING_MISMATCH")
            row = journal.get(self.launch_id)
            facts = journal.get_facts(self.launch_id)
            if (row["state"] != "STARTING" or row["fact_sha256"] != digest(fact_envelope)
                    or facts.get("resume_permit") != fact_envelope
                    or row["request_sha256"] != payload["request_sha256"]
                    or row["grant_id"] != payload["grant_id"]):
                raise WindowsHostBlocked("RESUME_PERMIT_NOT_DURABLE")
            if canary_proof is None:
                raise WindowsHostBlocked("ISOLATION_CANARIES_NOT_QUALIFIED")
            if not isinstance(security_policy, DeploymentSecurityPolicy) or not isinstance(expected_scope, VerificationScope):
                raise WindowsHostBlocked("SECURITY_POLICY_OR_SCOPE_REQUIRED")
            if (security_policy.host_instance != host_instance
                    or security_policy.deployment_policy_sha256 != payload["policy_sha256"]
                    or security_policy.security_policy_sha256 != payload["security_policy_sha256"]):
                raise WindowsHostBlocked("SECURITY_POLICY_BINDING_MISMATCH")
            self._assert_isolation_invariants()
            check_now = int(time.time()) if now is None else now
            qualification = CanaryQualificationGate.evaluate(
                canary_proof,
                host_catalogue=catalogue,
                security_policy=security_policy,
                now=check_now,
                expected_scope=expected_scope,
                executor_token_handle=executor_token_handle,
            )
            if (qualification.get("production_eligible") is not True
                    or qualification.get("evidence_tier") != "REAL_OS_VERIFIED"
                    or qualification.get("qualification_id") != expected_qualification_id
                    or qualification.get("security_policy_sha256") != payload["security_policy_sha256"]
                    or digest(canary_proof) != payload["canary_proof_sha256"]
                    or digest(expected_scope.to_dict()) != payload["scope_sha256"]):
                code = qualification.get("reason_code") or "CANARY_QUALIFICATION_BINDING_MISMATCH"
                raise WindowsHostBlocked(code, {"blockers": qualification.get("blockers", [])})
            return self._do_resume()

    def _drain_pipe(self, handle, limit):
        if not handle:
            return b"", False
        native = _launch_api()
        out = bytearray()
        truncated = False
        while True:
            avail = wintypes.DWORD()
            if not native.kernel32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(avail), None):
                break
            if avail.value == 0:
                break
            to_read = min(int(avail.value), 65536)
            buf = ctypes.create_string_buffer(to_read)
            read_n = wintypes.DWORD()
            if not native.kernel32.ReadFile(handle, buf, to_read, ctypes.byref(read_n), None) or read_n.value == 0:
                break
            chunk = buf.raw[:read_n.value]
            if len(out) < limit:
                take = min(len(chunk), limit - len(out))
                out.extend(chunk[:take])
                if take < len(chunk):
                    truncated = True
            else:
                truncated = True
        return bytes(out), truncated

    def collect_output(self, max_bytes=None):
        """Non-blocking bounded read of allowlisted stdout/stderr pipes."""
        with self._lock:
            if self._collected_output is not None:
                return copy.deepcopy(self._collected_output)
            limit = self._output_max_bytes if max_bytes is None else int(max_bytes)
            stdout_raw, out_trunc = self._drain_pipe(self._stdout_read, limit)
            stderr_raw, err_trunc = self._drain_pipe(self._stderr_read, limit)
            result = {
                "stdout_bytes": len(stdout_raw),
                "stderr_bytes": len(stderr_raw),
                "stdout_sha256": hashlib.sha256(stdout_raw).hexdigest(),
                "stderr_sha256": hashlib.sha256(stderr_raw).hexdigest(),
                "stdout_preview": stdout_raw.decode("utf-8", errors="replace"),
                "stderr_preview": stderr_raw.decode("utf-8", errors="replace"),
                "truncated": bool(out_trunc or err_trunc),
            }
            if self._closed or (self._last_poll and self._last_poll.get("process_exited")):
                self._collected_output = result
            return copy.deepcopy(result)

    def poll(self):
        with self._lock:
            if self._closed:
                return copy.deepcopy(self._last_poll)
            finished = self._native.wait_process(self._process, 0)
            active = self._native.job_active_processes(self._job)
            result = {"pid": self.pid, "state": self._state,
                      "process_exited": finished, "active_processes": active,
                      "tree_empty": active == 0,
                      "exit_code": self._native.get_exit_code(self._process) if finished else None,
                      "measurement_source": "WINDOWS_PROCESS_HANDLE_AND_JOB_QUERY"}
            self._last_poll = result
            return copy.deepcopy(result)

    def cancel(self, reason="CANCELLED"):
        with self._lock:
            if self._closed:
                return copy.deepcopy(self._last_poll)
            self._native.terminate_job(self._job, 1)
            if not self._native.wait_process(self._process, 3000):
                raise WindowsHostBlocked("PROCESS_TERMINATION_NOT_CONFIRMED")
            deadline = time.monotonic() + 3
            while self._native.job_active_processes(self._job):
                if time.monotonic() >= deadline:
                    raise WindowsHostBlocked("JOB_CLEANUP_NOT_CONFIRMED")
                time.sleep(0.01)
            self._state = "CANCELLED"
            result = self.poll()
            result["reason"] = reason
            return result

    def close(self):
        with self._lock:
            if self._closed:
                return
            cancellation_error = None
            close_errors = []
            try:
                if self._state != "CANCELLED":
                    self.cancel("CLOSE")
            except BaseException as exc:
                cancellation_error = exc
                self._last_poll = {"pid": self.pid, "state": "UNKNOWN",
                    "process_exited": None, "active_processes": None,
                    "tree_empty": None, "exit_code": None,
                    "cleanup_error": str(exc)}
            finally:
                # KILL_ON_JOB_CLOSE remains an independent cleanup mechanism.
                # Each close is attempted even if another fails. Retain failed
                # handles so a later close retries only resources still owned.
                for name in ("_job", "_thread", "_process", "_pinned", "_stdout_read", "_stderr_read"):
                    handle = getattr(self, name)
                    if not handle:
                        continue
                    try:
                        if not self._native.kernel32.CloseHandle(handle):
                            raise _error("CloseHandle(" + name + ")")
                    except BaseException as exc:
                        close_errors.append({"resource": name, "error": str(exc)})
                    else:
                        setattr(self, name, None)
                self._closed = not any(getattr(self, name) for name in
                    ("_job", "_thread", "_process", "_pinned", "_stdout_read", "_stderr_read"))
            if cancellation_error is not None or close_errors:
                raise WindowsHostBlocked("HANDLE_CLEANUP_FAILED", {
                    "cancellation_error": str(cancellation_error) if cancellation_error else None,
                    "close_errors": close_errors}) from cancellation_error

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class WindowsIsolationBackend:
    """Two-phase native AppContainer preparation; live canary qualification remains required."""
    backend_id = "windows-appcontainer"

    def preflight(self, *, profile_name=None, token_handle=None, capabilities=(),
                  canary_proof=None, host_catalogue=None, deployment=None,
                  security_policy=None, expected_scope=None, now=None) -> dict:
        from .security_policy import CanaryQualificationGate, DeploymentSecurityPolicy
        host = measure_current_process()
        blockers = []
        executor = None
        if not profile_name:
            blockers.append("PREPROVISIONED_PROFILE_REQUIRED")
        if token_handle is None:
            blockers.append("DEDICATED_TOKEN_REQUIRED")
        else:
            executor = measure_token(token_handle)
            if executor["sid"] == host["sid"]:
                blockers.append("EXECUTOR_SID_NOT_DISTINCT")
            if executor["token_type"] != "PRIMARY":
                blockers.append("EXECUTOR_PRIMARY_TOKEN_REQUIRED")
        if capabilities:
            blockers.append("CAPABILITIES_NOT_SUPPORTED")

        check_now = int(time.time()) if now is None else now
        qualification = CanaryQualificationGate.evaluate(
            canary_proof,
            host_catalogue=host_catalogue,
            security_policy=security_policy,
            now=check_now,
            expected_scope=expected_scope,
            executor_token_handle=token_handle,
        )
        from .protocol import digest
        proof_sha256 = digest(canary_proof) if type(canary_proof) is dict else None
        canary_verified = qualification.get("production_eligible") is True
        app_sid = (security_policy.appcontainer_sid
                   if isinstance(security_policy, DeploymentSecurityPolicy) else None)
        if not canary_verified:
            blockers.extend(qualification.get("blockers", []))
        elif not security_policy.matches_deployment(deployment) or profile_name != security_policy.profile_name:
            canary_verified = False
            blockers.append("SECURITY_POLICY_DEPLOYMENT_MISMATCH")

        if not canary_verified:
            if not blockers:
                blockers.append("ISOLATION_CANARIES_NOT_QUALIFIED")
            return {"status": "BLOCKED", "code": blockers[0], "blockers": blockers,
                    "launch_supported": False, "suspended_preparation_implemented": True,
                    "host": host, "executor": executor,
                    "executor_sid": executor["sid"] if executor else None,
                    "appcontainer_sid": app_sid,
                    "file_canary_verified": False, "network_canary_verified": False,
                    "qualification": qualification,
                    "canary_proof_sha256": proof_sha256,
                    "profile_name": profile_name, "profile_provisioning_status": "NOT_VERIFIED",
                    "filesystem_boundary": "NOT_VERIFIED", "network_boundary": "NOT_VERIFIED"}

        return {"status": "READY", "code": "OK", "blockers": [],
                "launch_supported": True, "suspended_preparation_implemented": True,
                "host": host, "executor": executor,
                "executor_sid": executor["sid"],
                "appcontainer_sid": app_sid,
                "qualification": qualification,
                "canary_proof_sha256": proof_sha256,
                "file_canary_verified": True, "network_canary_verified": True,
                "profile_name": profile_name, "profile_provisioning_status": "VERIFIED_BY_CANARY",
                "filesystem_boundary": "VERIFIED_CANARY", "network_boundary": "VERIFIED_CANARY"}

    def launch(self, *args, **kwargs):
        raise WindowsHostBlocked("TWO_PHASE_LAUNCH_REQUIRED")

    def prepare_suspended(self, argv, *, cwd, env, launch_id, profile_name=None,
                          token_handle=None, expected_executor_sid=None,
                          expected_executable_sha256=None, expected_appcontainer_sid=None,
                          capabilities=(), inherited_handles=(),
                          capture_output=False, output_max_bytes=262144):
        """Create native suspended AppContainer under an already supplied dedicated token.

        No profile, credentials or privileges are created/configured. The caller
        must provision the token/profile/program ACLs separately. Atomic Job
        creation support is required; older hosts fail without fallback.
        The caller MUST close the returned control on every failure path.
        """
        native = _launch_api()
        if token_handle is None:
            raise WindowsHostBlocked("DEDICATED_TOKEN_REQUIRED")
        executor = measure_token(token_handle)
        host = measure_current_process()
        if executor["sid"] == host["sid"]:
            raise WindowsHostBlocked("EXECUTOR_SID_NOT_DISTINCT")
        if not expected_executor_sid or executor["sid"] != expected_executor_sid:
            raise WindowsHostBlocked("EXECUTOR_SID_PIN_MISMATCH")
        if executor["token_type"] != "PRIMARY" or executor["appcontainer"]:
            raise WindowsHostBlocked("DEDICATED_PRIMARY_BASE_TOKEN_REQUIRED")
        if executor["elevated"] or executor["integrity_rid"] > 0x2000:
            raise WindowsHostBlocked("EXECUTOR_TOKEN_TOO_PRIVILEGED")
        if capabilities or inherited_handles:
            raise WindowsHostBlocked("CAPABILITIES_OR_HANDLES_NOT_ALLOWED")
        if (type(argv) is not list or not argv or len(argv) > 256
                or any(type(a) is not str or "\0" in a for a in argv)
                or not os.path.isabs(argv[0]) or not argv[0].lower().endswith(".exe")):
            raise WindowsHostBlocked("EXECUTABLE_ARGV_INVALID")
        if not isinstance(cwd, str) or "\0" in cwd or not os.path.isabs(cwd) or not os.path.isdir(cwd):
            raise WindowsHostBlocked("WORK_DIRECTORY_INVALID")
        if (type(env) is not dict or not set(env) <= {"SystemRoot", "TEMP", "TMP", "LANG", "PYTHONIOENCODING"}
                or any(type(v) is not str or "\0" in v for v in env.values())):
            raise WindowsHostBlocked("ENVIRONMENT_NOT_ALLOWED")
        if not isinstance(launch_id, str) or not launch_id or "\0" in launch_id:
            raise WindowsHostBlocked("LAUNCH_ID_INVALID")
        if not isinstance(expected_executable_sha256, str) or not re.fullmatch("[0-9a-f]{64}", expected_executable_sha256):
            raise WindowsHostBlocked("EXECUTABLE_HASH_PIN_REQUIRED")
        app_sid = derive_appcontainer_sid(profile_name)
        if expected_appcontainer_sid is not None and app_sid != expected_appcontainer_sid:
            raise WindowsHostBlocked("APPCONTAINER_SID_PIN_MISMATCH")
        token = native.HANDLE()
        process_info = native.PROCESS_INFORMATION()
        job = pinned = None
        stdout_r = stdout_w = stderr_r = stderr_w = None
        control = None
        try:
            current = native.kernel32.GetCurrentProcess()
            if not native.kernel32.DuplicateHandle(current, token_handle, current,
                    ctypes.byref(token), 0, False, 2):
                raise _error("DuplicateHandle(executor token)")
            # Duplicate first, then remeasure to exclude caller handle reuse.
            if measure_token(token) != executor:
                raise WindowsHostBlocked("EXECUTOR_TOKEN_CHANGED")
            pinned = native.open_executable_pinned(argv[0])
            hasher = hashlib.sha256()
            buffer = ctypes.create_string_buffer(65536)
            count = wintypes.DWORD()
            while True:
                if not native.kernel32.ReadFile(pinned, buffer, len(buffer), ctypes.byref(count), None):
                    raise _error("ReadFile(pinned executable)")
                if not count.value:
                    break
                hasher.update(buffer.raw[:count.value])
            if hasher.hexdigest() != expected_executable_sha256:
                raise WindowsHostBlocked("EXECUTABLE_HASH_MISMATCH")
            job, flags = native.create_job(kill_on_close=True, active_limit=16)
            handle_flags = wintypes.DWORD()
            if not native.kernel32.GetHandleInformation(job, ctypes.byref(handle_flags)):
                raise _error("GetHandleInformation(job)")
            if handle_flags.value & 1:
                raise WindowsHostBlocked("JOB_HANDLE_INHERITABLE")
            allow_handles = ()
            if capture_output:
                stdout_r, stdout_w, stderr_r, stderr_w = _create_output_pipes()
                allow_handles = (stdout_w, stderr_w)
            class STARTUPINFOEXW(ctypes.Structure):
                _fields_ = [("StartupInfo", native.STARTUPINFOW),
                            ("lpAttributeList", ctypes.c_void_p)]
            with _StartupAttributes(app_sid, job, inherited_handles=allow_handles) as attributes:
                startup = STARTUPINFOEXW()
                startup.StartupInfo.cb = ctypes.sizeof(startup)
                if capture_output:
                    startup.StartupInfo.dwFlags = 0x00000100  # STARTF_USESTDHANDLES
                    startup.StartupInfo.hStdOutput = stdout_w
                    startup.StartupInfo.hStdError = stderr_w
                    startup.StartupInfo.hStdInput = 0
                startup.lpAttributeList = attributes.pointer
                command = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
                if len(command) >= 32767:
                    raise WindowsHostBlocked("COMMAND_LINE_TOO_LONG")
                environment = ctypes.create_unicode_buffer("\0".join(
                    f"{key}={value}" for key, value in sorted(env.items(), key=lambda x: x[0].upper())) + "\0\0")
                creation_flags = native.CREATE_SUSPENDED | native.CREATE_UNICODE_ENVIRONMENT | native.CREATE_NO_WINDOW | 0x80000
                if not native.advapi32.CreateProcessAsUserW(token, argv[0], command,
                        None, None, bool(capture_output), creation_flags, environment, cwd,
                        ctypes.cast(ctypes.byref(startup), ctypes.POINTER(native.STARTUPINFOW)),
                        ctypes.cast(ctypes.byref(process_info), ctypes.c_void_p) if False else ctypes.byref(process_info)):
                    raise _error("CreateProcessAsUserW(AppContainer)")
            for write_h in (stdout_w, stderr_w):
                if write_h:
                    native.kernel32.CloseHandle(write_h)
            stdout_w = stderr_w = None
            inside = wintypes.BOOL()
            if not native.kernel32.IsProcessInJob(process_info.hProcess, job, ctypes.byref(inside)):
                raise _error("IsProcessInJob")
            if not inside.value:
                raise WindowsHostBlocked("CHILD_NOT_IN_PRIVATE_JOB")
            child = _measure_process_handle(process_info.hProcess, process_info.dwProcessId)
            if (child["sid"] != expected_executor_sid or not child["appcontainer"]
                    or child["appcontainer_sid"] != app_sid or child["capabilities"]
                    or child["integrity_rid"] > 0x1000 or child["elevated"]):
                raise WindowsHostBlocked("SUSPENDED_CHILD_ISOLATION_MISMATCH", child)
            # Path/loader support still requires deployed immutable executable directories.
            if os.path.normcase(os.path.realpath(child["image_path"])) != os.path.normcase(os.path.realpath(argv[0])):
                raise WindowsHostBlocked("SUSPENDED_CHILD_IMAGE_MISMATCH")
            child.update(launch_id=launch_id, host_sid=host["sid"], profile_name=profile_name,
                         executable_sha256=expected_executable_sha256,
                         job_limit_flags=flags, job_assigned=True, job_kill_on_close=True,
                         inherited_handles=list(allow_handles), process_state="SUSPENDED", started=False,
                         filesystem_boundary="NOT_VERIFIED", network_boundary="NOT_VERIFIED",
                         profile_provisioning_status="NOT_VERIFIED")
            control = _SuspendedControl(process_info, job, child, launch_id=launch_id, pinned=pinned,
                                        stdout_read=stdout_r, stderr_read=stderr_r,
                                        output_max_bytes=output_max_bytes)
            return control
        finally:
            prior_error = sys.exc_info()[1]
            if token:
                native.kernel32.CloseHandle(token)
            for write_h in (stdout_w, stderr_w):
                if write_h:
                    native.kernel32.CloseHandle(write_h)
            if control is None:
                cleanup_errors = []
                try:
                    if job:
                        try:
                            native.terminate_job(job, 1)
                        except OSError as exc:
                            cleanup_errors.append(str(exc))
                    if process_info.hProcess:
                        try:
                            if native.is_process_alive(process_info.hProcess):
                                if not native.kernel32.TerminateProcess(process_info.hProcess, 1):
                                    raise _error("TerminateProcess(failed prepare)")
                            if not native.wait_process(process_info.hProcess, 3000):
                                cleanup_errors.append("process termination not confirmed")
                        except OSError as exc:
                            cleanup_errors.append(str(exc))
                finally:
                    for handle in (process_info.hThread, process_info.hProcess, job, pinned, stdout_r, stderr_r):
                        if handle and not native.kernel32.CloseHandle(handle):
                            cleanup_errors.append(str(_error("CloseHandle(failed prepare)")))
                if cleanup_errors:
                    raise WindowsHostBlocked("PREPARE_CLEANUP_FAILED", {
                        "cleanup_errors": cleanup_errors,
                        "prior_error": repr(prior_error) if prior_error else None}) from prior_error
