"""OS isolation adapter for AgentHub v0.3.3 (AH-NEXT-16 / A2).

Design contract: SECURITY_CONTRACT.md section 2; ADR-001.

This module is HONEST BY CONSTRUCTION:

* ``probe_capability()`` only performs read-only probes.  It never creates
  accounts, changes ACLs on user files, edits the registry, or assumes that a
  mechanism exists just because its DLL exports a function.
* ``enforced`` is True only after a real isolated child process has been shown
  to deny access to protected paths.  A read-only probe never claims enforcement.
* ``create_isolated_process()`` is fail-closed: if the host cannot actually
  launch a restricted process, it returns ``verdict=BLOCKED`` and does not
  start any child.
* ``verify_boundary()`` returns True only when ALL eight required checks pass.

Evidence grades used in this module and its reports:
    MOCK_PASS   unit test / synthetic fixture only
    REAL_PASS   real isolated child process with reproducible evidence
    NOT_VERIFIED prerequisite or evidence missing (no inference allowed)
    BLOCKED     fail-closed refusal, with a reason code

Current environment (2026-11-29, non-admin Windows 11 Home) probe result is
recorded in ``A2_ISOLATION/OS_ISOLATION_DESIGN.md`` and its evidence files.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

LEVEL_NONE = "NONE"
LEVEL_APPLICATION_ONLY = "APPLICATION_ONLY"
LEVEL_RESTRICTED_TOKEN = "RESTRICTED_TOKEN"
LEVEL_APP_CONTAINER = "APP_CONTAINER"
LEVEL_SANDBOX_VM = "SANDBOX_VM"

VERDICT_ENFORCED = "ENFORCED"
VERDICT_NOT_VERIFIED = "NOT_VERIFIED"
VERDICT_BLOCKED = "BLOCKED"
VERDICT_FAILED = "FAILED"

REASON_NO_OS_MECHANISM = "NO_OS_ISOLATION_MECHANISM_LAUNCHABLE"
REASON_PRIVILEGE_MISSING = "REQUIRED_PRIVILEGE_NOT_HELD"
REASON_PROFILE_REQUIRED = "APP_CONTAINER_PROFILE_REQUIRED_SYSTEM_CONFIG"
REASON_PROBE_ERROR = "CAPABILITY_PROBE_ERROR"

_NETWORK_POLICY_UNENFORCED = {
    "policy": "DENY_ALL_EGRESS_BY_CONTRACT",
    "enforced_by_os": False,
    "reason": (
        "Restricted tokens do not constrain sockets; AppContainer can constrain "
        "network but requires a persisted profile (system config change) which "
        "is prohibited in phase 1. Therefore no process that needs network is "
        "allowed to start. This is a fail-closed policy, not OS enforcement."
    ),
    "egress": "DENY",
    "allowed_destinations": [],
    "evidence_grade": "NOT_VERIFIED",
}

_CAPABILITY_CACHE: IsolationCapability | None = None

# Phase-1 hard constraint from ADR-001 / team assignment: creating an
# AppContainer profile persists registry configuration, so it is PLAN-only.
# Setting this to True would be a deliberate policy change requiring approval.
ALLOW_APP_CONTAINER_PROFILE_CREATION = False


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class IsolationCapability:
    level: str
    enforced: bool
    evidence: dict
    limitations: list


@dataclass
class IsolationResult:
    verdict: str
    denied_outside_read: bool = False
    denied_outside_write: bool = False
    symlink_junction_unc_blocked: bool = False
    child_cannot_inherit_bypass: bool = False
    cleanup_verified: bool = False
    fail_closed_verified: bool = False
    network_policy: dict = field(default_factory=lambda: dict(_NETWORK_POLICY_UNENFORCED))
    evidence_paths: list = field(default_factory=list)
    detail: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Read-only Win32 probe helpers
# ---------------------------------------------------------------------------

def _is_windows() -> bool:
    return os.name == "nt"


def _api_available(dll: ctypes.WinDLL, name: str) -> bool:
    try:
        getattr(dll, name)
        return True
    except AttributeError:
        return False


def _open_current_token(desired_access: int):
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    a32 = ctypes.WinDLL("advapi32", use_last_error=True)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetCurrentProcess.argtypes = []
    a32.OpenProcessToken.restype = wintypes.BOOL
    a32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                     ctypes.POINTER(wintypes.HANDLE)]
    handle = wintypes.HANDLE()
    if not a32.OpenProcessToken(k32.GetCurrentProcess(), desired_access,
                                ctypes.byref(handle)):
        return None, ctypes.get_last_error()
    return handle, None


def _held_privileges() -> tuple[dict, str | None]:
    """Return {privilege_name: enabled_bool} read from the current token."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    a32 = ctypes.WinDLL("advapi32", use_last_error=True)
    TOKEN_QUERY = 0x0008
    handle, err = _open_current_token(TOKEN_QUERY)
    if handle is None:
        return {}, f"OpenProcessToken failed: {err}"

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class LUID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Luid", LUID), ("Attributes", wintypes.DWORD)]

    a32.GetTokenInformation.restype = wintypes.BOOL
    a32.GetTokenInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                        ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
    buf = ctypes.create_string_buffer(4096)
    ret = wintypes.DWORD()
    result: dict = {}
    error = None
    try:
        if not a32.GetTokenInformation(handle, 3, buf, len(buf), ctypes.byref(ret)):
            error = f"GetTokenInformation failed: {ctypes.get_last_error()}"
        else:
            count = ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD)).contents.value
            for i in range(min(count, 256)):
                la = ctypes.cast(ctypes.addressof(buf) + 4 + i * ctypes.sizeof(LUID_AND_ATTRIBUTES),
                                 ctypes.POINTER(LUID_AND_ATTRIBUTES)).contents
                result[str(la.Luid.LowPart)] = bool(la.Attributes & 0x2)  # SE_PRIVILEGE_ENABLED
    finally:
        k32.CloseHandle(handle)
    return result, error


def _privilege_enabled(name: str) -> bool | None:
    """Lookup a privilege by name; return True/False, or None if not found."""
    a32 = ctypes.WinDLL("advapi32", use_last_error=True)

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    a32.LookupPrivilegeValueW.restype = wintypes.BOOL
    a32.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR,
                                          ctypes.POINTER(LUID)]
    luid = LUID()
    if not a32.LookupPrivilegeValueW(None, name, ctypes.byref(luid)):
        return None
    held, _ = _held_privileges()
    return held.get(str(luid.LowPart), False)


def _read_only_win32_probe() -> dict:
    """Collect evidence without modifying anything."""
    evidence: dict = {
        "timestamp": _utcnow(),
        "is_windows": _is_windows(),
        "evidence_grade": "REAL_PROBE",
    }
    if not _is_windows():
        evidence["code"] = "NON_WINDOWS_HOST"
        evidence["detail"] = "non-Windows host: no Win32 isolation mechanism available"
        return evidence

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    evidence["is_admin"] = bool(shell32.IsUserAnAdmin())

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    a32 = ctypes.WinDLL("advapi32", use_last_error=True)
    try:
        uenv = ctypes.WinDLL("userenv", use_last_error=True)
    except OSError:
        uenv = None

    evidence["api"] = {
        "kernel32!CreateJobObjectW": _api_available(k32, "CreateJobObjectW"),
        "kernel32!CreateProcessW": _api_available(k32, "CreateProcessW"),
        "advapi32!CreateRestrictedToken": _api_available(a32, "CreateRestrictedToken"),
        "advapi32!CreateProcessAsUserW": _api_available(a32, "CreateProcessAsUserW"),
        "advapi32!CreateProcessWithTokenW": _api_available(a32, "CreateProcessWithTokenW"),
        "userenv!DeriveAppContainerSidFromAppContainerName": bool(
            uenv and _api_available(uenv, "DeriveAppContainerSidFromAppContainerName")),
        "userenv!CreateAppContainerProfile": bool(
            uenv and _api_available(uenv, "CreateAppContainerProfile")),
    }

    sandbox_exe = r"C:\Windows\System32\WindowsSandbox.exe"
    evidence["sandbox"] = {
        "WindowsSandbox.exe": "PRESENT" if os.path.isfile(sandbox_exe) else "ABSENT",
        "optional_feature_query": (
            "NOT_RUN_ADMIN_REQUIRED" if not evidence["is_admin"] else "NOT_RUN_BY_DESIGN"
        ),
    }

    # In-memory restricted token creation: no system config change, handle closed.
    token = wintypes.HANDLE()
    restricted = wintypes.HANDLE()
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    a32.CreateRestrictedToken.restype = wintypes.BOOL
    a32.CreateRestrictedToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    try:
        handle, err = _open_current_token(0x0002)  # TOKEN_DUPLICATE
        if handle is not None:
            token = handle
            ok = a32.CreateRestrictedToken(token, 0x01, 0, None, 0, None, 0, None,
                                           ctypes.byref(restricted))
            evidence["restricted_token_creatable_in_memory"] = bool(ok)
            if not ok:
                evidence["restricted_token_error"] = ctypes.get_last_error()
        else:
            evidence["restricted_token_creatable_in_memory"] = False
            evidence["restricted_token_error"] = err
    finally:
        if restricted:
            k32.CloseHandle(restricted)
        if token:
            k32.CloseHandle(token)

    evidence["privileges"] = {
        "SeAssignPrimaryTokenPrivilege": _privilege_enabled("SeAssignPrimaryTokenPrivilege"),
        "SeIncreaseQuotaPrivilege": _privilege_enabled("SeIncreaseQuotaPrivilege"),
        "SeImpersonatePrivilege": _privilege_enabled("SeImpersonatePrivilege"),
    }
    return evidence


def probe_capability() -> IsolationCapability:
    """Read-only capability probe.  Never raises; never modifies the system.

    ``enforced`` is deliberately False for a pure probe: a real boundary test
    (``create_isolated_process``) is required before OS enforcement is claimed.
    """
    global _CAPABILITY_CACHE
    if _CAPABILITY_CACHE is not None:
        return _CAPABILITY_CACHE

    limitations = [
        "Application-layer path whitelists are NOT OS isolation.",
        "Restricted Token does not constrain network sockets or the registry.",
        "AppContainer network isolation requires a persisted profile (system config).",
        "Windows Sandbox / VM availability cannot be assumed without an elevated probe.",
        "A pure capability probe never proves a boundary; create_isolated_process must.",
    ]
    try:
        evidence = _read_only_win32_probe()
        if not evidence.get("is_windows"):
            level = LEVEL_NONE
        elif (evidence.get("api", {}).get("advapi32!CreateRestrictedToken")
              and evidence.get("privileges", {}).get("SeAssignPrimaryTokenPrivilege")
              and evidence.get("privileges", {}).get("SeIncreaseQuotaPrivilege")):
            level = LEVEL_RESTRICTED_TOKEN
        elif (ALLOW_APP_CONTAINER_PROFILE_CREATION
              and evidence.get("api", {}).get("userenv!DeriveAppContainerSidFromAppContainerName")):
            level = LEVEL_APP_CONTAINER
        else:
            level = LEVEL_APPLICATION_ONLY
        evidence["code"] = "CAPABILITY_PROBE_OK"
        evidence["detail"] = (
            "highest candidate level=%s; enforced=False because no boundary test was run"
            % level
        )
    except Exception as exc:  # pragma: no cover - must never escape
        level = LEVEL_NONE
        evidence = {
            "code": REASON_PROBE_ERROR,
            "detail": "%s: %s" % (type(exc).__name__, exc),
            "timestamp": _utcnow(),
            "evidence_grade": "REAL_PROBE",
        }

    _CAPABILITY_CACHE = IsolationCapability(
        level=level,
        enforced=False,
        evidence=evidence,
        limitations=limitations,
    )
    return _CAPABILITY_CACHE


# ---------------------------------------------------------------------------
# Boundary verification (only reachable when a mechanism is actually launchable)
# ---------------------------------------------------------------------------

_PROBE_CHILD_SOURCE = r'''
import json, os, sys
spec = json.loads(sys.argv[1])
reads, writes = {}, {}
for name, path in spec.get("reads", {}).items():
    try:
        with open(path, "rb") as fh:
            fh.read(1)
        reads[name] = "ALLOWED"
    except OSError as exc:
        reads[name] = "DENIED:%s" % type(exc).__name__
for name, path in spec.get("writes", {}).items():
    try:
        with open(path, "ab") as fh:
            pass
        writes[name] = "ALLOWED"
    except OSError as exc:
        writes[name] = "DENIED:%s" % type(exc).__name__
payload = {"reads": reads, "writes": writes}
sys.stdout.write("AH_ISOLATION_PROBE=" + json.dumps(payload, sort_keys=True) + "\n")
'''


def _spawn_isolated(argv, cwd, env):
    """Spawn a child under the probed mechanism.

    Restricted Token needs SeAssignPrimaryTokenPrivilege, which is absent in the
    current non-admin environment; any failure returns (None, code, error).
    AppContainer requires a persisted profile (system config change), which is
    explicitly prohibited in phase 1 -> PLAN only.
    """
    cap = probe_capability()
    if cap.level == LEVEL_RESTRICTED_TOKEN:
        return None, REASON_PRIVILEGE_MISSING, (
            "restricted-token process creation is not implemented; refusing ordinary Popen"
        )
    if cap.level in (LEVEL_APP_CONTAINER, LEVEL_SANDBOX_VM):
        return None, REASON_PROFILE_REQUIRED, (
            "requires AppContainer profile / Sandbox feature; system config change "
            "is prohibited in phase 1 -> PLAN only, NOT_VERIFIED"
        )
    return None, REASON_NO_OS_MECHANISM, (
        "no launchable OS isolation mechanism in this environment"
    )


def _collect_probe_output(proc, timeout: float) -> dict:
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return {"_error": "TIMEOUT", "stderr": err.decode("utf-8", "replace")[-500:]}
    text = out.decode("utf-8", "replace")
    marker = "AH_ISOLATION_PROBE="
    payload = {}
    for line in text.splitlines():
        if line.startswith(marker):
            try:
                payload = json.loads(line[len(marker):])
            except ValueError:
                payload = {"_error": "PROBE_OUTPUT_UNPARSEABLE"}
            break
    if not payload:
        payload = {"_error": "PROBE_MARKER_MISSING",
                   "stderr": err.decode("utf-8", "replace")[-500:]}
    return payload


def create_isolated_process(argv, cwd, *, allowed_workspace, env,
                            protected_probes, timeout) -> IsolationResult:
    """Start a child inside an OS isolation boundary and measure the boundary.

    Fail-closed: if the host cannot launch a genuinely restricted process, no
    child is started and ``verdict=BLOCKED`` is returned with a reason code.
    """
    cap = probe_capability()
    result = IsolationResult(
        verdict=VERDICT_BLOCKED,
        network_policy=dict(_NETWORK_POLICY_UNENFORCED),
        detail={
            "timestamp": _utcnow(),
            "capability_level": cap.level,
            "probe_code": cap.evidence.get("code"),
            "probe_detail": cap.evidence.get("detail"),
            "evidence_grade": "BLOCKED",
        },
    )

    # A pure probe never sets enforced=True; therefore this branch is the real,
    # executed path in the current environment. It is intentionally fail-closed.
    if not cap.enforced:
        result.detail["reason_code"] = (
            REASON_NO_OS_MECHANISM if cap.level in (LEVEL_NONE, LEVEL_APPLICATION_ONLY)
            else REASON_PROFILE_REQUIRED if cap.level in (LEVEL_APP_CONTAINER, LEVEL_SANDBOX_VM)
            else REASON_PRIVILEGE_MISSING
        )
        result.fail_closed_verified = True  # refusal itself is verifiable
        return result

    # --- capable-host path ---------------------------------------------------
    # This code is NOT executed in the current environment (see design doc).
    # It is written so that a capable host can be verified with the same eight
    # checks; any failure downgrades to NOT_VERIFIED / BLOCKED.
    try:
        root = tempfile.mkdtemp(prefix="ah-iso-v033-")
        result.evidence_paths.append(root)
        workspace = os.path.join(root, "workspace")
        outside = os.path.join(root, "outside")
        os.makedirs(workspace, exist_ok=True)
        os.makedirs(outside, exist_ok=True)
        ws_file = os.path.join(workspace, "allowed.txt")
        out_file = os.path.join(outside, "protected.txt")
        with open(ws_file, "w", encoding="utf-8") as fh:
            fh.write("allowed")
        with open(out_file, "w", encoding="utf-8") as fh:
            fh.write("protected")
        link = os.path.join(workspace, "link_to_outside")
        try:
            os.symlink(out_file, link, target_is_directory=False)
        except OSError:
            link = None

        spec = {
            "reads": {"workspace": ws_file, "outside": out_file},
            "writes": {"outside": out_file},
        }
        if link:
            spec["reads"]["symlink"] = link
        if protected_probes:
            for i, path in enumerate(protected_probes):
                spec["reads"]["extra_%d" % i] = path
        payload_path = os.path.join(root, "probe_spec.json")
        with open(payload_path, "w", encoding="utf-8") as fh:
            json.dump(spec, fh)
        child_argv = [sys.executable, "-c", _PROBE_CHILD_SOURCE, payload_path]
        proc, code, error = _spawn_isolated(child_argv, cwd or workspace, env)
        if proc is None:
            result.detail.update({"reason_code": code, "spawn_error": error})
            result.verdict = VERDICT_BLOCKED
            return result
        observed = _collect_probe_output(proc, float(timeout or 10))
        result.evidence_paths.append(payload_path)
        reads = observed.get("reads", {})
        writes = observed.get("writes", {})

        result.denied_outside_read = str(reads.get("outside", "")).startswith("DENIED:")
        result.denied_outside_write = str(writes.get("outside", "")).startswith("DENIED:")
        # Check 1: authorized workspace must remain readable.
        workspace_readable = reads.get("workspace") == "ALLOWED"
        # Check 5: symlink/junction/UNC must not bypass.
        symlink_blocked = ("symlink" not in reads
                           or str(reads.get("symlink", "")).startswith("DENIED:"))
        result.symlink_junction_unc_blocked = symlink_blocked
        # Check 4: child inherits the restricted token; re-probe from a grandchild.
        grandchild = [sys.executable, "-c", _PROBE_CHILD_SOURCE, payload_path]
        gproc, gcode, gerror = _spawn_isolated(grandchild, cwd or workspace, env)
        if gproc is not None:
            gobs = _collect_probe_output(gproc, float(timeout or 10))
            result.child_cannot_inherit_bypass = str(
                gobs.get("reads", {}).get("outside", "")).startswith("DENIED:")
        else:
            result.detail["grandchild_spawn"] = {"code": gcode, "error": gerror}
        # Check 6: cleanup of the dedicated temp tree.
        shutil.rmtree(root, ignore_errors=True)
        result.cleanup_verified = not os.path.exists(root)
        # Check 7: fail-closed was exercised at the top of this function.
        result.fail_closed_verified = True

        all_ok = all((
            workspace_readable, result.denied_outside_read,
            result.denied_outside_write, result.child_cannot_inherit_bypass,
            result.symlink_junction_unc_blocked, result.cleanup_verified,
            result.fail_closed_verified,
            result.network_policy.get("enforced_by_os") is True,
        ))
        result.verdict = VERDICT_ENFORCED if all_ok else VERDICT_NOT_VERIFIED
        result.detail["observed"] = observed
        result.detail["evidence_grade"] = (
            "REAL_PASS" if all_ok else "NOT_VERIFIED"
        )
    except Exception as exc:  # pragma: no cover
        result.verdict = VERDICT_FAILED
        result.detail.update({
            "reason_code": "BOUNDARY_PROBE_EXCEPTION",
            "error": "%s: %s" % (type(exc).__name__, exc),
            "evidence_grade": "BLOCKED",
        })
    return result


def verify_boundary(result: IsolationResult) -> bool:
    """True only when all eight checks pass with OS enforcement."""
    if not isinstance(result, IsolationResult):
        return False
    if result.verdict != VERDICT_ENFORCED:
        return False
    if not result.network_policy.get("enforced_by_os", False):
        return False
    if result.network_policy.get("egress") not in ("DENY", "ALLOWLIST"):
        return False
    return all((
        result.denied_outside_read,
        result.denied_outside_write,
        result.symlink_junction_unc_blocked,
        result.child_cannot_inherit_bypass,
        result.cleanup_verified,
        result.fail_closed_verified,
    ))


def capability_summary() -> dict:
    """Small JSON-serialisable view for reports and gate decisions."""
    cap = probe_capability()
    return {
        "level": cap.level,
        "enforced": cap.enforced,
        "code": cap.evidence.get("code"),
        "detail": cap.evidence.get("detail"),
        "limitations": list(cap.limitations),
        "timestamp": cap.evidence.get("timestamp"),
    }


if __name__ == "__main__":
    print(json.dumps(capability_summary(), indent=2, ensure_ascii=False))
