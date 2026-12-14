"""PERSONAL_LOCAL Host Launch Broker -- real process execution, no fabricated facts.

What this module actually does:

* ``subprocess.Popen`` creates a real OS process with a real PID obtained from
  the OS (never a generated/synthetic integer).
* stdout/stderr are inherited files opened by the Host before the child starts.
* wall-clock timeout is enforced by a Host watchdog thread that terminates the
  process tree; ``taskkill /T /F`` is used on Windows, ``killpg`` on POSIX.
* cancel terminates the same tree through the same code path.
* the launch/outcome facts are SHA-256 digests over canonically encoded bodies
  built from OS measurements. They are explicitly UNSIGNED. A digest is not a
  signature and the claim is never upgraded to a sandbox.

What it deliberately does not do: no OS principal separation, no filesystem or
network boundary, no ACL/registry/service change, no token/cookie/key access,
no Codex, no formal-platform access, no retry. ``ISOLATION_CLAIM`` is always
``PROCESS_LIFECYCLE_ONLY_NOT_A_SANDBOX``.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from agenthub_workers.storage import atomic_write_json, sha256_file, utc_now

MODE = "PERSONAL_LOCAL"
ISOLATION_CLAIM = "PROCESS_LIFECYCLE_ONLY_NOT_A_SANDBOX"
LAUNCH_REQUEST_SCHEMA = "agenthub.launch-request/1"
LAUNCH_FACT_SCHEMA = "agenthub.personal-local-launch-fact/1"
OUTCOME_FACT_SCHEMA = "agenthub.personal-local-outcome-fact/1"

MAX_STDOUT_BYTES = 8 * 1024 * 1024
MAX_TIMEOUT_SECONDS = 3600
MIN_TIMEOUT_SECONDS = 1
# Bounded post-exit settle. Node/Electron-style CLIs can leave helper processes
# alive for a fraction of a second after the parent exits 0. Re-measure at most
# TREE_SETTLE_ATTEMPTS times, TREE_SETTLE_INTERVAL_SECONDS apart (bounded
# cumulative wait <= 0.8s). A persistent residual is still UNCERTAIN; this is
# lifecycle cleanup only, never an artifact-check bypass or an unbounded wait.
TREE_SETTLE_ATTEMPTS = 5
TREE_SETTLE_INTERVAL_SECONDS = 0.2
TERMINAL_OUTCOMES = frozenset({"SUCCEEDED", "FAILED", "TIMEOUT", "CANCELLED",
                               "OUTPUT_LIMIT_EXCEEDED"})

# Fields signed by agenthub_workers.broker_port.build_launch_request. Keep the
# execution tier and its derived flags in the digest so a TEST_ONLY or local
# owner request cannot be promoted by changing an unhashed field.
REQUEST_FIELDS = (
    "schema", "adapter_id", "client_id", "task_id", "leader_task_id", "plan_id",
    "step_id", "run_id", "attempt_id", "session_id", "argv", "cwd", "env",
    "timeout_seconds", "prompt_sha256", "input_manifest_sha256", "budget",
    "execution_tier", "execution_mode", "production_eligible", "test_only",
    "require_host_fact", "real_mode",
)

_IS_WINDOWS = os.name == "nt"
_SENSITIVE_ENV = re.compile(
    r"(?i)(TOKEN|PASSWORD|PASSWD|SECRET|COOKIE|AUTH|API_KEY|APIKEY|"
    r"ACCESS_KEY|PRIVATE_KEY|CREDENTIAL|BEARER)"
)


def canonical_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha256_obj(value) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def _hex64(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(
        c in "0123456789abcdefABCDEF" for c in value)


def _filetime_to_utc(low: int, high: int) -> str:
    ticks = (high << 32) | low
    epoch_offset = 116444736000000000
    seconds = (ticks - epoch_offset) / 10_000_000
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="milliseconds")


def _process_creation_windows(pid: int):
    """Measure process creation time with GetProcessTimes. Returns (dict, source)."""
    try:
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return {}, "OPEN_PROCESS_FAILED"
        try:
            creation, _exit, _kernel, _user = (wintypes.FILETIME() for _ in range(4))
            ok = kernel32.GetProcessTimes(handle, ctypes.byref(creation),
                                          ctypes.byref(_exit), ctypes.byref(_kernel),
                                          ctypes.byref(_user))
            if not ok:
                return {}, "GET_PROCESS_TIMES_FAILED"
            raw = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
            return {
                "process_creation_filetime": raw,
                "process_start_time_utc": _filetime_to_utc(
                    creation.dwLowDateTime, creation.dwHighDateTime),
            }, "WINDOWS_GET_PROCESS_TIMES"
        finally:
            kernel32.CloseHandle(handle)
    except Exception as exc:  # measurement must be honest about failure
        return {}, "MEASUREMENT_FAILED:%s" % type(exc).__name__


def _process_creation_posix(pid: int):
    try:
        stat_path = Path("/proc") / str(pid) / "stat"
        content = stat_path.read_text(encoding="utf-8")
        # field 2 is the comm in parentheses and may contain spaces
        rest = content[content.rfind(")") + 2:].split()
        starttime = int(rest[19])  # field 22 -> index 19 after comm
        btime = None
        for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines():
            if line.startswith("btime "):
                btime = int(line.split()[1])
                break
        if btime is None:
            return {}, "POSIX_BTIME_MISSING"
        ticks = os.sysconf("SC_CLK_TCK")
        utc = datetime.fromtimestamp(btime + starttime / ticks, timezone.utc).isoformat(
            timespec="milliseconds")
        return {"process_starttime_ticks": starttime,
                "process_start_time_utc": utc}, "POSIX_PROC_STARTTIME"
    except Exception as exc:
        return {}, "MEASUREMENT_FAILED:%s" % type(exc).__name__


def measure_process(pid: int):
    """Return (measurement dict, source). Never invents a creation time."""
    if _IS_WINDOWS:
        return _process_creation_windows(pid)
    return _process_creation_posix(pid)


def _descendants_windows(root_pid: int):
    """Enumerate live descendants with Toolhelp32 (real OS process snapshot)."""
    try:
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
        if snapshot == -1:  # INVALID_HANDLE_VALUE
            return None
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            children = {}
            if kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
                while True:
                    children.setdefault(entry.th32ParentProcessID, []).append(
                        entry.th32ProcessID)
                    if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                        break
        finally:
            kernel32.CloseHandle(snapshot)
        result, seen, stack = set(), {root_pid}, list(children.get(root_pid, []))
        while stack:
            pid = stack.pop()
            if pid in seen:
                continue
            seen.add(pid)
            result.add(pid)
            stack.extend(children.get(pid, []))
        return result
    except Exception:
        return None


def _descendants_posix(root_pid: int):
    try:
        parents = {}
        for item in Path("/proc").iterdir():
            if not item.name.isdigit():
                continue
            try:
                text = (item / "stat").read_text(encoding="utf-8")
                rest = text[text.rfind(")") + 2:].split()
                parents[int(item.name)] = int(rest[1])  # field 4 = ppid
            except (OSError, ValueError, IndexError):
                continue
        result, seen, stack = set(), {root_pid}, [
            pid for pid, parent in parents.items() if parent == root_pid]
        while stack:
            pid = stack.pop()
            if pid in seen:
                continue
            seen.add(pid)
            result.add(pid)
            stack.extend(child for child, parent in parents.items() if parent == pid)
        return result
    except Exception:
        return None


def tree_snapshot(root_pid: int):
    """Return (live_pids, source). A failure is reported, never assumed empty."""
    descendants = (_descendants_windows(root_pid) if _IS_WINDOWS
                   else _descendants_posix(root_pid))
    if descendants is None:
        return None, "TREE_SNAPSHOT_FAILED"
    live = set()
    for pid in descendants | {root_pid}:
        try:
            if _IS_WINDOWS:
                from ctypes import wintypes
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                h = kernel32.OpenProcess(0x1000, False, pid)
                if h:
                    code = ctypes.c_ulong()
                    ok = kernel32.GetExitCodeProcess(h, ctypes.byref(code))
                    kernel32.CloseHandle(h)
                    if ok and code.value == 259:  # STILL_ACTIVE
                        live.add(pid)
            else:
                if os.path.exists("/proc/%d" % pid):
                    live.add(pid)
        except Exception:
            continue
    source = ("WINDOWS_TOOLHELP32_GETEXITCODEPROCESS" if _IS_WINDOWS
              else "POSIX_PROC_SCAN")
    return live, source


@dataclass
class _Handle:
    prepared: dict
    spec: dict
    launch_id: str
    pid: int
    proc: subprocess.Popen | None
    stdout_path: str
    stderr_path: str
    stdout_fh: object
    stderr_fh: object
    start_monotonic: float
    start_wall_utc: str
    timeout_seconds: int
    launch_fact: dict
    evidence_dir: str
    finalized: bool = False
    outcome: dict = field(default_factory=dict)
    timed_out: bool = False
    cancelled: bool = False
    kill_record: dict | None = None
    tree_source: str | None = None
    live_pids: list = field(default_factory=list)


class PersonalLocalHostBroker:
    """A Host-side broker that really spawns and supervises one process per launch."""

    is_host_broker = True
    test_only = True
    mode = MODE
    isolation_claim = ISOLATION_CLAIM
    is_sandbox = False

    def __init__(self, state_root, *, watchdog_interval=0.1):
        self.state_root = Path(state_root).resolve()
        self.state_root.mkdir(parents=True, exist_ok=True)
        self._handles: dict[str, _Handle] = {}
        self._lock = threading.RLock()
        self._watchdog_interval = watchdog_interval
        self._host_instance_id = "%s:%d" % (
            socket.gethostname() or "unknown-host", os.getpid())

    # -------------------------------------------------------------- doctor
    def doctor(self):
        return {
            "status": "SUPPORTED_TEST_ONLY",
            "reason_code": "OK",
            "detail": ("PERSONAL_LOCAL: real Popen/tree-kill/timeout; "
                       "not an enterprise or OS sandbox"),
            "host_fact_verification": "SELF_MEASURED_SHA256_UNSIGNED",
            "isolation_mode": MODE,
            "isolation_claim": ISOLATION_CLAIM,
            "is_sandbox": False,
            "capabilities": {
                "real_popen": True,
                "process_tree_kill": "TASKKILL_T_F" if _IS_WINDOWS else "POSIX_KILLPG",
                "wall_clock_timeout": True,
                "cancel": True,
                "output_size_cap": MAX_STDOUT_BYTES,
                "cpu_limit": "POSIX_RLIMIT_CPU" if not _IS_WINDOWS else "NOT_IMPLEMENTED_WINDOWS",
                "memory_limit": "POSIX_RLIMIT_AS" if not _IS_WINDOWS else "NOT_IMPLEMENTED_WINDOWS",
                "filesystem_isolation": False,
                "network_isolation": False,
                "principal_isolation": False,
                "signed_facts": False,
            },
            "test_only": True,
        }

    # ------------------------------------------------------------- prepare
    def prepare(self, request):
        if not isinstance(request, dict):
            raise ValueError("launch request must be an object")
        if request.get("schema") != LAUNCH_REQUEST_SCHEMA:
            raise ValueError("wrong launch request schema")
        optional_request_fields = {"expected_artifacts", "artifact_root", "model", "operation_kind"}
        allowed_request_fields = set(REQUEST_FIELDS) | optional_request_fields | {"request_sha256"}
        if not set(REQUEST_FIELDS).issubset(request) or not set(request).issubset(allowed_request_fields):
            raise ValueError("launch request fields do not match the personal-local contract")
        if (request.get("execution_tier") != "TEST_ONLY"
                or request.get("execution_mode") != "TEST_ONLY"
                or request.get("production_eligible") is not False
                or request.get("test_only") is not True
                or request.get("real_mode") is not False):
            raise ValueError("EXECUTION_TIER_MISMATCH")
        argv = request.get("argv")
        cwd = request.get("cwd")
        timeout = request.get("timeout_seconds")
        env = request.get("env")
        if not isinstance(argv, list) or not argv or not all(
                isinstance(x, str) and x for x in argv):
            raise ValueError("argv must be a non-empty list of strings")
        if not isinstance(cwd, str) or not os.path.isabs(cwd) or not os.path.isdir(cwd):
            raise ValueError("cwd must be an existing absolute directory")
        if not isinstance(timeout, int) or isinstance(timeout, bool) or not (
                MIN_TIMEOUT_SECONDS <= timeout <= MAX_TIMEOUT_SECONDS):
            raise ValueError("timeout_seconds must be an int in [1, 3600]")
        if not isinstance(env, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
            raise ValueError("env must be a string->string object")
        for key in env:
            if _SENSITIVE_ENV.search(key):
                raise ValueError("credential-shaped environment key refused: %s" % key)
        if request.get("request_sha256") != sha256_obj({
                k: v for k, v in request.items() if k != "request_sha256"}):
            raise ValueError("request_sha256 does not bind the launch request")

        launch_id = "AHPL-" + os.urandom(8).hex()
        evidence_dir = self.state_root / "launches" / launch_id
        evidence_dir.mkdir(parents=True, exist_ok=False)
        stdout_path = evidence_dir / "stdout.log"
        stderr_path = evidence_dir / "stderr.log"
        spec = dict(request)
        prepared = {
            "schema": "agenthub.launch-response/1",
            "state": "PREPARED",
            "status": "PREPARED",
            "prepared_id": launch_id,
            "launch_id": launch_id,
            "host_authorized": True,
            "grant": {"mode": MODE, "kind": "PERSONAL_LOCAL_PREPARED_NOT_AUTHORITY_GRANT",
                      "launch_id": launch_id},
            "launch_request": spec,
            "stdout_path": str(stdout_path),
            "stderr_path": str(stderr_path),
            "evidence_dir": str(evidence_dir),
            "isolation_mode": MODE,
            "isolation_claim": ISOLATION_CLAIM,
            "is_sandbox": False,
            "test_only": True,
        }
        prepared["prepared_sha256"] = sha256_obj(prepared)
        atomic_write_json(evidence_dir / "prepared.json", prepared)
        return prepared

    def verify_launch_fact(self, response):
        """Verify the self-measured digest; it is NOT an Ed25519 signature."""
        fact = response.get("launch_fact") if isinstance(response, dict) else None
        if not isinstance(fact, dict) or fact.get("schema") != LAUNCH_FACT_SCHEMA:
            return False
        digest = fact.get("fact_sha256")
        body = {k: v for k, v in fact.items() if k != "fact_sha256"}
        if not _hex64(digest) or sha256_obj(body) != digest:
            return False
        return (fact.get("started") is True and isinstance(fact.get("executor_pid"), int)
                and fact["executor_pid"] > 0 and fact.get("signed") is False
                and fact.get("is_sandbox") is False)

    # ---------------------------------------------------------------- start
    def start(self, prepared):
        if not isinstance(prepared, dict) or prepared.get("prepared_sha256") != sha256_obj(
                {k: v for k, v in prepared.items() if k != "prepared_sha256"}):
            return {"started": False, "state": "NOT_STARTED",
                    "reason_code": "PREPARED_SPEC_CHANGED",
                    "detail": "prepared request changed between prepare and start"}
        spec = prepared["launch_request"]
        launch_id = prepared["launch_id"]
        stdout_path = Path(prepared["stdout_path"])
        stderr_path = Path(prepared["stderr_path"])
        stdout_fh = stderr_fh = None
        try:
            stdout_fh = stdout_path.open("xb")
            stderr_fh = stderr_path.open("xb")
        except OSError as exc:
            for fh in (stdout_fh, stderr_fh):
                if fh is not None:
                    fh.close()
            return {"started": False, "state": "NOT_STARTED",
                    "reason_code": "EVIDENCE_OPEN_FAILED", "detail": str(exc)}

        env = {k: v for k, v in spec["env"].items() if not _SENSITIVE_ENV.search(k)}
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        timeout = int(spec["timeout_seconds"])

        kwargs = dict(args=list(spec["argv"]), cwd=spec["cwd"], env=env,
                      stdin=subprocess.DEVNULL, stdout=stdout_fh, stderr=stderr_fh,
                      close_fds=True)
        if _IS_WINDOWS:
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | \
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            kwargs["start_new_session"] = True
            kwargs["preexec_fn"] = self._posix_limits(timeout)

        try:
            proc = subprocess.Popen(**kwargs)  # real OS process, real PID
        except Exception as exc:
            return {"started": False, "state": "NOT_STARTED",
                    "reason_code": "PROCESS_CREATE_FAILED",
                    "detail": "%s: %s" % (type(exc).__name__, exc)}

        finally:
            # Popen duplicates the descriptors for the child before returning.
            # Release our copies even if no later cleanup request arrives.
            for stream in (stdout_fh, stderr_fh):
                try:
                    stream.close()
                except OSError:
                    # The child may already be running. Keep tracking its PID.
                    # cleanup() can retry closing the parent handle.
                    pass

        measured, source = measure_process(proc.pid)
        start_wall = utc_now()
        fact_body = {
            "schema": LAUNCH_FACT_SCHEMA,
            "launch_id": launch_id,
            "grant_id": None,
            "grant_source": "NO_AUTHORITY_GRANT_PERSONAL_LOCAL",
            "run_id": spec.get("run_id"),
            "attempt_id": spec.get("attempt_id"),
            "task_id": spec.get("task_id"),
            "argv_sha256": sha256_obj(list(spec["argv"])),
            "env_sha256": sha256_obj(env),
            "cwd": spec["cwd"],
            "executor_pid": int(proc.pid),
            "process_start_time_utc": measured.get("process_start_time_utc"),
            "process_start_time_source": source,
            "process_creation_filetime": measured.get("process_creation_filetime"),
            "process_starttime_ticks": measured.get("process_starttime_ticks"),
            "started": True,
            "started_at": start_wall,
            "isolation_mode": MODE,
            "isolation_claim": ISOLATION_CLAIM,
            "is_sandbox": False,
            "test_only": True,
            "host_instance_id": self._host_instance_id,
            "signed": False,
            "signature": None,
            "claim_basis": "REAL_POPEN_OS_MEASUREMENT_UNSIGNED_DIGEST",
        }
        fact_body["fact_sha256"] = sha256_obj(fact_body)
        evidence_dir = Path(prepared["evidence_dir"])
        atomic_write_json(evidence_dir / "launch_fact.json", fact_body)

        handle = _Handle(
            prepared=prepared, spec=spec, launch_id=launch_id, pid=int(proc.pid),
            proc=proc, stdout_path=str(stdout_path), stderr_path=str(stderr_path),
            stdout_fh=stdout_fh, stderr_fh=stderr_fh,
            start_monotonic=time.monotonic(), start_wall_utc=start_wall,
            timeout_seconds=timeout, launch_fact=fact_body, evidence_dir=str(evidence_dir),
        )
        with self._lock:
            self._handles[launch_id] = handle
        threading.Thread(target=self._watchdog, args=(handle,), daemon=True,
                         name="ah-personal-watchdog-%s" % launch_id).start()
        return {
            "started": True, "state": "STARTED", "launch_id": launch_id,
            "pid": int(proc.pid), "stdout_path": str(stdout_path),
            "stderr_path": str(stderr_path), "launch_fact": fact_body,
            "host_fact_verified": False,
            "fact_verification": "PORT_MUST_RECHECK_SELF_MEASURED_DIGEST",
            "test_only": True, "isolation_claim": ISOLATION_CLAIM,
            "detail": "real Popen created; pid measured from OS",
        }

    @staticmethod
    def _posix_limits(timeout):
        def apply():
            try:
                import resource
                cpu = max(1, int(timeout) + 1)
                resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
                resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024,
                                                        512 * 1024 * 1024))
            except Exception:
                pass
        return apply

    # ------------------------------------------------------------ watchdog
    def _watchdog(self, handle):
        deadline = handle.start_monotonic + handle.timeout_seconds
        while True:
            with self._lock:
                if handle.finalized:
                    return
                remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._kill_and_finalize(handle, "TIMEOUT", timed_out=True)
                return
            time.sleep(min(self._watchdog_interval, max(0.01, remaining)))

    def _kill_tree(self, handle):
        if handle.kill_record is not None:
            return handle.kill_record
        record = {"method": None, "returncode": None, "detail": None,
                  "tree_source": None}
        try:
            if _IS_WINDOWS:
                completed = subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(handle.pid)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    stdin=subprocess.DEVNULL, timeout=15)
                record.update({
                    "method": "TASKKILL_T_F", "returncode": completed.returncode,
                    "detail": (completed.stdout or b"").decode("utf-8", "replace")[:2000],
                    "stderr": (completed.stderr or b"").decode("utf-8", "replace")[:2000],
                    "tree_source": "WINDOWS_TASKKILL_TREE",
                })
            else:
                try:
                    os.killpg(os.getpgid(handle.pid), signal.SIGKILL)
                    record.update({"method": "POSIX_KILLPG", "returncode": 0,
                                   "tree_source": "POSIX_PROCESS_GROUP"})
                except ProcessLookupError:
                    record.update({"method": "POSIX_KILLPG", "returncode": 0,
                                   "detail": "process group already gone",
                                   "tree_source": "POSIX_PROCESS_GROUP"})
            if handle.proc is not None and handle.proc.poll() is None:
                try:
                    handle.proc.kill()
                    record["fallback"] = "POPEN_KILL"
                except OSError:
                    pass
            if handle.proc is not None:
                try:
                    handle.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    record["wait"] = "TIMEOUT_AFTER_KILL"
        except Exception as exc:
            record["detail"] = "kill failed: %s: %s" % (type(exc).__name__, exc)
        handle.kill_record = record
        return record

    def _settle_tree_after_kill(self, handle):
        """Re-measure the child tree after a kill for a bounded number of tries.

        Returns ``(live, tree_source, attempts)``; ``attempts`` is the number of
        re-snapshots actually performed and is recorded as evidence. The
        residual is reported as-is: a still-non-empty tree must keep the
        outcome UNCERTAIN. Nothing here waits without a bound or turns a
        residual into a success.
        """
        live, tree_source = tree_snapshot(handle.pid)
        attempts = 1
        while attempts < TREE_SETTLE_ATTEMPTS and live:
            time.sleep(TREE_SETTLE_INTERVAL_SECONDS)
            live, tree_source = tree_snapshot(handle.pid)
            attempts += 1
        return live, tree_source, attempts

    def _artifact_hashes(self, spec):
        """Hash declared artifacts from the real cwd; a miss stays a miss."""
        cwd = Path(spec["cwd"]).resolve()
        expected = spec.get("expected_artifacts") or []
        records = []
        for entry in expected:
            rel = entry["path"] if isinstance(entry, dict) else str(entry)
            candidate = cwd / rel
            record = {"path": rel, "sha256": None, "present": False}
            try:
                resolved = candidate.resolve()
                resolved.relative_to(cwd)
                if any(part in {"..", ""} for part in Path(rel).parts):
                    record["reason"] = "ARTIFACT_UNSAFE_PATH"
                elif resolved.is_file() and not resolved.is_symlink():
                    record["sha256"] = sha256_file(resolved)
                    record["present"] = True
                else:
                    record["reason"] = "ARTIFACT_MISSING"
            except (OSError, ValueError):
                record["reason"] = "ARTIFACT_UNSAFE_PATH"
            records.append(record)
        present = [r["sha256"] for r in records if r["sha256"]]
        return records, (sha256_obj(sorted(present)) if present else None)

    def _finalize(self, handle, outcome, exit_code=None, *, timed_out=False,
                  cancelled=False, note=None):
        """Produce at most one outcome fact per launch."""
        with self._lock:
            if handle.finalized:
                return handle.outcome
            handle.finalized = True
            handle.timed_out = timed_out
            handle.cancelled = cancelled
            live, tree_source = tree_snapshot(handle.pid)
            handle.live_pids = sorted(live) if live else []
            handle.tree_source = tree_source
            tree_empty = not live
            residual_reason = None
            settle_attempts = 0
            if outcome == "SUCCEEDED" and not tree_empty:
                # Parent exited cleanly but children remain: terminate them and
                # re-measure with a bounded settle. This is lifecycle cleanup,
                # not a sandbox claim and not a bypass of artifact checks.
                self._kill_tree(handle)
                live, tree_source, settle_attempts = self._settle_tree_after_kill(handle)
                handle.live_pids = sorted(live) if live else []
                handle.tree_source = tree_source
                tree_empty = not live
                note = (note or "") + (
                    "; child tree terminated after parent exit; "
                    "settle_attempts=%d; settle_interval_seconds=%s; "
                    "settle_tree_source=%s" % (
                        settle_attempts, TREE_SETTLE_INTERVAL_SECONDS, tree_source))
                if tree_empty:
                    note += "; tree cleared within bounded settle"
                else:
                    # Persistent residual: keep UNCERTAIN and give an actionable
                    # reason_code in the fact. Never silently claim success.
                    residual_reason = "CHILD_TREE_RESIDUAL_UNCERTAIN"
                    note += "; residual live pids=%s" % (handle.live_pids,)
                    outcome = "UNCERTAIN"
            stdout_sha = sha256_file(handle.stdout_path)
            stderr_sha = sha256_file(handle.stderr_path)
            artifact_records, artifact_sha = self._artifact_hashes(handle.spec)
            body = {
                "schema": OUTCOME_FACT_SCHEMA,
                "launch_id": handle.launch_id,
                "run_id": handle.spec.get("run_id"),
                "attempt_id": handle.spec.get("attempt_id"),
                "task_id": handle.spec.get("task_id"),
                "executor_pid": handle.pid,
                "process_start_time_utc": handle.launch_fact.get("process_start_time_utc"),
                "outcome": outcome,
                "exit_code": exit_code,
                "timed_out": timed_out,
                "cancelled": cancelled,
                "reason_code": residual_reason or "OK",
                "tree_empty": tree_empty,
                "tree_active_processes": len(handle.live_pids),
                "tree_source": tree_source,
                "tree_settle_attempts": settle_attempts,
                "stdout_sha256": stdout_sha,
                "stderr_sha256": stderr_sha,
                "stdout_bytes": Path(handle.stdout_path).stat().st_size,
                "stderr_bytes": Path(handle.stderr_path).stat().st_size,
                "artifact_sha256": artifact_sha,
                "artifacts": artifact_records,
                "launch_fact_sha256": handle.launch_fact["fact_sha256"],
                "host_instance_id": self._host_instance_id,
                "issued_at": utc_now(),
                "isolation_claim": ISOLATION_CLAIM,
                "signed": False,
                "signature": None,
                "claim_basis": "REAL_OS_OBSERVATION_UNSIGNED_DIGEST",
                "note": note,
                "kill_record": handle.kill_record,
            }
            body["fact_sha256"] = sha256_obj(body)
            handle.outcome = body
            atomic_write_json(Path(handle.evidence_dir) / "outcome_fact.json", body)
            return body

    def _kill_and_finalize(self, handle, outcome, *, timed_out=False, cancelled=False):
        with self._lock:
            if handle.finalized:
                return handle.outcome
            if handle.proc is not None and handle.proc.poll() is None:
                self._kill_tree(handle)
            else:
                live, _ = tree_snapshot(handle.pid)
                if live:
                    self._kill_tree(handle)
            code = handle.proc.poll() if handle.proc is not None else None
            return self._finalize(handle, outcome, exit_code=code,
                                  timed_out=timed_out, cancelled=cancelled,
                                  note="process tree terminated by broker")

    def _response(self, handle, state, *, reason_code="OK", detail=None):
        response = {
            "state": state, "status": state, "reason_code": reason_code,
            "detail": detail, "started": True, "pid": handle.pid,
            "launch_id": handle.launch_id,
            "stdout_path": handle.stdout_path, "stderr_path": handle.stderr_path,
            "elapsed_seconds": round(time.monotonic() - handle.start_monotonic, 3),
            "timed_out": handle.timed_out, "cancelled": handle.cancelled,
            "tree_empty": (not handle.live_pids) if handle.outcome else None,
            "tree_active_processes": len(handle.live_pids),
            "test_only": True, "isolation_claim": ISOLATION_CLAIM,
        }
        if handle.outcome:
            response["outcome"] = handle.outcome["outcome"]
            response["exit_code"] = handle.outcome.get("exit_code")
            response["outcome_fact"] = handle.outcome
            response["stdout_sha256"] = handle.outcome["stdout_sha256"]
            response["stderr_sha256"] = handle.outcome["stderr_sha256"]
        return response

    # ---------------------------------------------------------------- poll
    def poll(self, handle_ref, *, wait_seconds=0.25):
        launch_id = handle_ref.get("launch_id") if isinstance(handle_ref, dict) else None
        with self._lock:
            handle = self._handles.get(launch_id)
        if handle is None:
            return {"state": "UNKNOWN", "status": "UNKNOWN",
                    "reason_code": "NO_LIVE_HANDLE", "started": False,
                    "detail": "no in-process supervisor handle; use reconcile"}
        with self._lock:
            if handle.finalized:
                return self._response(handle, handle.outcome["outcome"])
            code = handle.proc.poll() if handle.proc is not None else None
        if code is not None:
            self._finalize(handle, "SUCCEEDED" if code == 0 else "FAILED",
                           exit_code=int(code))
            return self._response(handle, handle.outcome["outcome"])
        for path in (handle.stdout_path, handle.stderr_path):
            try:
                if Path(path).stat().st_size > MAX_STDOUT_BYTES:
                    self._kill_and_finalize(handle, "OUTPUT_LIMIT_EXCEEDED",
                                            timed_out=True)
                    return self._response(handle, "OUTPUT_LIMIT_EXCEEDED",
                                          reason_code="OUTPUT_LIMIT_EXCEEDED")
            except OSError:
                pass
        if handle.proc is not None:
            try:
                handle.proc.wait(timeout=max(0.0, min(wait_seconds, 0.25)))
            except subprocess.TimeoutExpired:
                pass
        with self._lock:
            if handle.finalized:
                return self._response(handle, handle.outcome["outcome"])
            code = handle.proc.poll() if handle.proc is not None else None
        if code is not None:
            self._finalize(handle, "SUCCEEDED" if code == 0 else "FAILED",
                           exit_code=int(code))
            return self._response(handle, handle.outcome["outcome"])
        return self._response(handle, "RUNNING")

    # -------------------------------------------------------------- cancel
    def cancel(self, handle_ref):
        launch_id = handle_ref.get("launch_id") if isinstance(handle_ref, dict) else None
        with self._lock:
            handle = self._handles.get(launch_id)
        if handle is None:
            return {"state": "UNKNOWN", "status": "UNKNOWN",
                    "reason_code": "NO_LIVE_HANDLE"}
        if handle.finalized:
            return self._response(handle, handle.outcome["outcome"],
                                  reason_code="ALREADY_TERMINAL")
        self._kill_and_finalize(handle, "CANCELLED", cancelled=True)
        return self._response(handle, "CANCELLED", reason_code="CANCELLED")

    # ----------------------------------------------------------- reconcile
    def reconcile(self, handle_ref):
        launch_id = handle_ref.get("launch_id") if isinstance(handle_ref, dict) else None
        with self._lock:
            handle = self._handles.get(launch_id)
        if handle is not None:
            if handle.finalized:
                return self._response(handle, handle.outcome["outcome"],
                                      reason_code="RECONCILED_TERMINAL")
            return self.poll(handle_ref, wait_seconds=0)
        # No in-process handle: try an OS reattach keyed by pid + creation time.
        evidence_dir = None
        if launch_id:
            evidence_dir = self.state_root / "launches" / launch_id
        fact_path = evidence_dir / "launch_fact.json" if evidence_dir else None
        if fact_path is None or not fact_path.is_file():
            return {"state": "UNKNOWN", "status": "UNKNOWN", "started": None,
                    "reason_code": "UNKNOWN_REQUIRES_RECONCILE",
                    "detail": "no launch evidence to reattach"}
        fact = json.loads(fact_path.read_text(encoding="utf-8"))
        pid = fact.get("executor_pid")
        measured, source = measure_process(pid) if pid else ({}, "NO_PID")
        expected_ticks = fact.get("process_starttime_ticks")
        expected_ft = fact.get("process_creation_filetime")
        same = ((expected_ticks is not None and expected_ticks == measured.get(
            "process_starttime_ticks")) or (expected_ft is not None and
            expected_ft == measured.get("process_creation_filetime")))
        if not same:
            return {"state": "UNKNOWN", "status": "UNKNOWN", "started": None,
                    "reason_code": "UNKNOWN_PROCESS_GONE",
                    "detail": "pid is gone or reused; creation time does not match",
                    "reattach_source": source}
        live, tree_source = tree_snapshot(pid)
        if live:
            return {"state": "RUNNING", "status": "RUNNING", "started": True,
                    "pid": pid, "reason_code": "REATTACHED_OS_HANDLE",
                    "reattach_source": source, "tree_source": tree_source,
                    "tree_active_processes": len(live)}
        return {"state": "UNKNOWN", "status": "UNKNOWN", "started": True,
                "pid": pid, "reason_code": "UNKNOWN_REQUIRES_RECONCILE",
                "detail": "reattached identity but exit code is not observable",
                "reattach_source": source}

    # ------------------------------------------------------------- cleanup
    def cleanup(self, handle_ref):
        launch_id = handle_ref.get("launch_id") if isinstance(handle_ref, dict) else None
        with self._lock:
            handle = self._handles.pop(launch_id, None)
        if handle is not None:
            for fh in (handle.stdout_fh, handle.stderr_fh):
                try:
                    fh.close()
                except OSError:
                    pass
        return {"state": "CLEANED", "status": "CLEANED", "reason_code": "CLEANED",
                "evidence_retained": True, "launch_id": launch_id,
                "detail": "supervisor handle released; evidence files retained"}
