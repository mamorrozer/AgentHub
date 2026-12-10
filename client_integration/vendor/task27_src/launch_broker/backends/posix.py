"""POSIX (Linux) process backend: real fork/exec, process-group lifecycle.

This is TEST_ONLY same-user by default.  ``linux-uid-cgroup`` adds a dedicated
uid and a cgroup v2 attach; both must be measured, never assumed.  cgroup is
lifecycle/resource control, not a complete filesystem/network sandbox.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

try:
    import pwd
except ImportError:  # pragma: no cover - Windows import safety
    pwd = None

from ..facts import SEAL, make_observation
from ..isolation import CLAIM_PROCESS_LIFECYCLE_ONLY, MODE_TEST_ONLY_SAME_USER
from .base import (BackendCapability, ExitStatus, ProcessBackend, SpawnContext,
                   SpawnControl)


class SpawnFailed(Exception):
    def __init__(self, code: str, detail: dict):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def _proc_root() -> Path:
    return Path("/proc")


def read_status(pid: int) -> dict:
    text = (_proc_root() / str(pid) / "status").read_text(encoding="utf-8")
    out = {"uid": None, "gid": None, "groups": []}
    for line in text.splitlines():
        if line.startswith("Uid:"):
            parts = line.split()
            out["uid"] = int(parts[1])
            out["effective_uid"] = int(parts[2])
        elif line.startswith("Gid:"):
            parts = line.split()
            out["gid"] = int(parts[1])
        elif line.startswith("Groups:"):
            out["groups"] = [int(x) for x in line.split()[1:]]
    return out


def read_stat(pid: int) -> dict:
    raw = (_proc_root() / str(pid) / "stat").read_text(encoding="utf-8")
    close = raw.rfind(")")
    fields = raw[close + 2:].split()
    return {
        "state": fields[0],
        "ppid": int(fields[1]),
        "pgrp": int(fields[2]),
        "session": int(fields[3]),
        "starttime": int(fields[19]),
    }


def boot_time() -> int:
    for line in (_proc_root() / "stat").read_text(encoding="utf-8").splitlines():
        if line.startswith("btime "):
            return int(line.split()[1])
    raise RuntimeError("/proc/stat has no btime")


def start_time_utc(pid: int) -> tuple[int, str]:
    stat = read_stat(pid)
    ticks = os.sysconf("SC_CLK_TCK")
    seconds = boot_time() + stat["starttime"] / ticks
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))
    return stat["starttime"], stamp


def process_group_members(pgid: int) -> list[int]:
    out = []
    for entry in _proc_root().iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            stat = read_stat(pid)
            if stat["pgrp"] == pgid and stat["state"] != "Z":
                out.append(pid)
        except (FileNotFoundError, ProcessLookupError, PermissionError, IndexError):
            continue
    return out


def real_image(pid: int) -> str:
    try:
        return os.readlink(str(_proc_root() / str(pid) / "exe"))
    except OSError:
        return ""


class CgroupV2Probe:
    def __init__(self, root: str | None = None):
        self.root = root

    def _mount(self) -> str:
        if self.root:
            return self.root
        try:
            for line in Path("/proc/self/mountinfo").read_text().splitlines():
                parts = line.split()
                if "cgroup2" in parts:
                    return parts[4]
        except OSError:
            pass
        return "/sys/fs/cgroup"

    def probe(self) -> dict:
        root = self._mount()
        if not os.path.isdir(root):
            return {"supported": False, "code": "CGROUP_V2_NOT_MOUNTED",
                    "detail": root, "path": None}
        probe_dir = os.path.join(root, f"ah30-probe-{os.getpid()}")
        try:
            os.mkdir(probe_dir)
        except OSError as exc:
            return {"supported": False, "code": "CGROUP_NOT_DELEGATED",
                    "detail": f"{exc.__class__.__name__}: {exc}", "path": root}
        try:
            try:
                Path(os.path.join(probe_dir, "pids.max")).write_text("32")
            except OSError:
                pass
            return {"supported": True, "code": "CGROUP_V2_AVAILABLE",
                    "detail": "delegated cgroup2 directory is writable", "path": root}
        finally:
            try:
                os.rmdir(probe_dir)
            except OSError:
                pass


def systemd_run_probe() -> dict:
    binary = shutil.which("systemd-run")
    if not binary:
        return {"supported": False, "code": "SYSTEMD_RUN_ABSENT",
                "detail": "systemd-run is not installed", "path": None}
    return {"supported": False, "code": "SYSTEMD_SCOPE_REQUIRES_APPROVAL",
            "detail": "systemd-run exists but executing scopes requires an approved deployment",
            "path": binary}


class PosixSpawnControl(SpawnControl):
    def __init__(self, *, proc: subprocess.Popen, observation, stdout_path: str,
                 stderr_path: str, timeout_seconds: int, pgid: int,
                 cgroup_path: str | None = None):
        self.proc = proc
        self.observation = observation
        self.pid = proc.pid
        self.stdout_path = stdout_path
        self.stderr_path = stderr_path
        self.timeout_seconds = timeout_seconds
        self.pgid = pgid
        self.cgroup_path = cgroup_path
        self._result = None
        self._closed = False

    def wait(self, timeout_seconds: float | None = None) -> ExitStatus:
        if self._result is not None:
            return self._result
        started = time.monotonic()
        timeout = self.timeout_seconds if timeout_seconds is None else float(timeout_seconds)
        timed_out = False
        try:
            self.proc.wait(timeout=timeout)
            exit_code = int(self.proc.returncode)
        except subprocess.TimeoutExpired:
            timed_out = True
            self.terminate_tree("TIMEOUT")
            try:
                self.proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass
            exit_code = 124
        active, empty, source = self.tree_state()
        if not empty and not timed_out:
            self.terminate_tree("TREE_LEAK")
            active, empty, source = self.tree_state()
        self._result = ExitStatus(
            exit_code=exit_code, timed_out=timed_out, tree_empty=empty,
            tree_active_processes=active, tree_source=source,
            duration_ms=int((time.monotonic() - started) * 1000))
        return self._result

    def terminate_tree(self, reason: str) -> None:
        if self.cgroup_path:
            try:
                Path(os.path.join(self.cgroup_path, "cgroup.kill")).write_text("1")
            except OSError:
                pass
        try:
            os.killpg(self.pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        for _ in range(40):
            if self.cgroup_path:
                try:
                    remaining = Path(os.path.join(self.cgroup_path, "cgroup.procs")).read_text().split()
                    if not remaining:
                        break
                except OSError:
                    break
            if not process_group_members(self.pgid):
                break
            time.sleep(0.05)

    def tree_state(self) -> tuple[int, bool, str]:
        if self.cgroup_path:
            try:
                remaining = Path(os.path.join(self.cgroup_path, "cgroup.procs")).read_text().split()
                return len(remaining), not remaining, "CGROUP_V2_PROCS"
            except OSError:
                pass
        alive = process_group_members(self.pgid)
        return len(alive), not alive, "PROC_PGRP_SCAN"

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.proc.poll() is None:
            self.terminate_tree("CLOSE")
        for stream in (self.proc.stdout, self.proc.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass

    def has_live_process(self) -> bool:
        return self.proc.poll() is None or bool(process_group_members(self.pgid))


class PosixProcessBackend(ProcessBackend):
    backend_id = "posix-process-group"
    platform = "linux"

    def probe(self) -> BackendCapability:
        host = self.measure_host_identity()
        ok = Path("/proc/self/stat").exists()
        return BackendCapability(
            backend_id=self.backend_id, supported=ok,
            code="PROC_PGRP_AVAILABLE" if ok else "PROC_UNAVAILABLE",
            detail="/proc process-group lifecycle", platform="linux",
            lifecycle_control="PROCESS_GROUP", is_sandbox=False,
            real_principal_available=False, measured_sid=host["sid"],
            measured_integrity="N/A", restricted_sid_count=0)

    def measure_host_identity(self) -> dict:
        identity = read_status(os.getpid())
        return {
            "sid": f"UID:{identity['uid']}",
            "uid": identity["uid"],
            "gid": identity["gid"],
            "groups": identity["groups"],
            "username": pwd.getpwuid(identity["uid"]).pw_name,
            "integrity": "N/A",
            "token_type": "POSIX_UID",
            "session_id": 0,
            "appcontainer": False,
            "restricted_sid_count": 0,
            "platform": "linux",
        }

    def resolve_executor(self, mode: str, account: str | None = None) -> dict:
        if mode in (MODE_TEST_ONLY_SAME_USER, "LOCAL_TRUSTED_OWNER"):
            host = self.measure_host_identity()
            return {**host, "principal_source": "MEASURED_PROC_STATUS",
                    "account_exists": True}
        target = account or ""
        try:
            uid = int(target)
        except (TypeError, ValueError):
            return {"sid": "", "principal_source": "UNMEASURED",
                    "account_exists": False}
        try:
            entry = pwd.getpwuid(uid)
        except KeyError:
            return {"sid": f"UID:{uid}", "principal_source": "MEASURED_ACCOUNT_LOOKUP",
                    "account_exists": False}
        return {
            "sid": f"UID:{uid}", "uid": uid, "gid": entry.pw_gid,
            "username": entry.pw_name, "integrity": "N/A",
            "token_type": "POSIX_UID", "session_id": 0, "appcontainer": False,
            "restricted_sid_count": 0,
            "principal_source": "MEASURED_ACCOUNT_LOOKUP", "account_exists": True,
        }

    def _base_popen_kwargs(self, binding, stdout_file, stderr_file):
        env = {}
        for pair in binding.env:
            key, value = pair.split("=", 1)
            env[key] = value
        return dict(
            args=list(binding.argv), cwd=binding.cwd, env=env,
            stdin=subprocess.DEVNULL, stdout=stdout_file, stderr=stderr_file,
            close_fds=True, start_new_session=True,
        )

    def _popen(self, binding, stdout_file, stderr_file, **extra):
        kwargs = self._base_popen_kwargs(binding, stdout_file, stderr_file)
        kwargs.update(extra)
        return subprocess.Popen(**kwargs)

    def spawn(self, binding, *, context: SpawnContext, stdout_path: str,
              stderr_path: str, work_dir: str) -> SpawnControl:
        return self._spawn(binding, context, stdout_path, stderr_path, uid=None,
                           gid=None, cgroup_path=None)

    def _spawn(self, binding, context, stdout_path, stderr_path, *, uid,
               gid, cgroup_path):
        from ..binding import (check_executable_hash, validate_cwd,
                               validate_executable_path)
        validate_cwd(binding.cwd, must_exist=True)
        validate_executable_path(binding.executable_path, must_exist=True)
        check_executable_hash(binding.executable_path, binding.executable_sha256)
        if uid is not None and uid == os.geteuid():
            raise SpawnFailed("PRINCIPAL_NOT_SEPARATED",
                              {"detail": "target uid equals host uid"})
        if uid is not None and os.geteuid() != 0:
            raise SpawnFailed("REQUIRES_ROOT",
                              {"detail": "dedicated uid requires an approved root/launcher"})
        out = open(stdout_path, "wb")
        err = open(stderr_path, "wb")
        extra = {}
        if uid is not None:
            extra.update({"user": uid, "group": gid, "extra_groups": []})
        try:
            proc = self._popen(binding, out, err, **extra)
        except Exception as exc:
            out.close(); err.close()
            raise SpawnFailed("SPAWN_FAILED", {"error": str(exc)}) from exc
        out.close(); err.close()
        if cgroup_path:
            try:
                Path(os.path.join(cgroup_path, "cgroup.procs")).write_text(str(proc.pid))
            except OSError as exc:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                raise SpawnFailed("CGROUP_ATTACH_FAILED", {"error": str(exc)}) from exc
        deadline = time.monotonic() + 2.0
        status = None
        while time.monotonic() < deadline:
            try:
                status = read_status(proc.pid)
                break
            except (FileNotFoundError, ProcessLookupError):
                time.sleep(0.01)
        if status is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise SpawnFailed("PROC_MEASUREMENT_FAILED",
                              {"detail": "could not read /proc/<pid>/status"})
        if uid is not None and status["uid"] != uid:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise SpawnFailed("EXECUTOR_TOKEN_SID_MISMATCH",
                              {"expected": f"UID:{uid}", "measured": f"UID:{status['uid']}"})
        ticks, utc = start_time_utc(proc.pid)
        observation = make_observation(
            seal=SEAL,
            launch_id=context.launch_id, grant_id=context.grant_id,
            attempt_id=context.attempt_id, pid=proc.pid,
            process_start_time_utc=utc, process_creation_filetime=ticks,
            executor_token_sid=f"UID:{status['uid']}",
            executor_integrity_level="N/A", executor_token_type="POSIX_UID",
            executor_session_id=0, executor_appcontainer=False,
            executor_restricted_sid_count=0,
            executor_image_path=real_image(proc.pid),
            job_name=cgroup_path or f"PGID-{proc.pid}",
            job_active_process_limit=0, job_limit_flags=0,
            job_kill_on_close=False, backend_id=self.backend_id,
            observation_source="OS_PROC", execution_mode=context.execution_mode,
            isolation_claim=context.isolation_claim, evidence_grade="OS_MEASURED",
            test_only=(context.execution_mode != "LOCAL_TRUSTED_OWNER"), started=True, not_started_reason="",
            host_instance_id=context.host_instance_id,
        )
        return PosixSpawnControl(
            proc=proc, observation=observation, stdout_path=stdout_path,
            stderr_path=stderr_path, timeout_seconds=context.timeout_seconds,
            pgid=proc.pid, cgroup_path=cgroup_path)

    def reattach(self, launch_row: dict, *, context: SpawnContext) -> SpawnControl:
        pid = int(launch_row["pid"])
        expected = int(launch_row["creation_ticks"])
        try:
            ticks, _ = start_time_utc(pid)
        except (FileNotFoundError, ProcessLookupError):
            raise SpawnFailed("PROCESS_GONE", {"pid": pid})
        if ticks != expected:
            raise SpawnFailed("REATTACH_FAILED", {"detail": "PID was reused"})
        raise SpawnFailed("REATTACH_UNSUPPORTED",
                          {"detail": "POSIX reattach uses process-group monitor only"})


class PosixReattachedControl(SpawnControl):
    """Read-only monitor for a live process after Host restart."""

    def __init__(self, *, pid: int, expected_ticks: int, stdout_path: str,
                 stderr_path: str, timeout_seconds: int):
        self.pid = pid
        self.expected_ticks = expected_ticks
        self.stdout_path = stdout_path
        self.stderr_path = stderr_path
        self.timeout_seconds = timeout_seconds
        self.observation = None
        self._result = None

    def wait(self, timeout_seconds: float | None = None) -> ExitStatus:
        if self._result is not None:
            return self._result
        started = time.monotonic()
        timeout = self.timeout_seconds if timeout_seconds is None else float(timeout_seconds)
        timed_out = False
        while time.monotonic() - started < timeout:
            try:
                stat = read_stat(self.pid)
            except (FileNotFoundError, ProcessLookupError):
                break
            if stat["state"] == "Z":
                break
            time.sleep(0.02)
        else:
            timed_out = True
            self.terminate_tree("TIMEOUT_REATTACH")
        active, empty, source = self.tree_state()
        self._result = ExitStatus(
            exit_code=124 if timed_out else 0, timed_out=timed_out,
            tree_empty=empty, tree_active_processes=active,
            tree_source=source + "_REATTACH",
            duration_ms=int((time.monotonic() - started) * 1000))
        return self._result

    def terminate_tree(self, reason: str) -> None:
        try:
            os.killpg(self.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def tree_state(self) -> tuple[int, bool, str]:
        alive = process_group_members(self.pid)
        return len(alive), not alive, "PROC_PGRP_REATTACH"

    def close(self) -> None:
        pass


class LinuxUidCgroupBackend(PosixProcessBackend):
    backend_id = "linux-uid-cgroup"

    def __init__(self, *, uid: int, gid: int, cgroup_root: str | None = None):
        self.uid = int(uid)
        self.gid = int(gid)
        self.cgroup_probe = CgroupV2Probe(cgroup_root)

    def probe(self) -> BackendCapability:
        host = self.measure_host_identity()
        cg = self.cgroup_probe.probe()
        separated = self.uid != os.geteuid()
        supported = bool(cg["supported"]) and separated and os.geteuid() == 0
        code = cg["code"] if cg["supported"] else cg["code"]
        if not separated:
            code = "PRINCIPAL_NOT_SEPARATED"
        elif os.geteuid() != 0:
            code = "REQUIRES_ROOT"
        return BackendCapability(
            backend_id=self.backend_id, supported=supported, code=code,
            detail=cg["detail"], platform="linux",
            lifecycle_control="CGROUP_V2+UID", is_sandbox=False,
            real_principal_available=separated, measured_sid=host["sid"],
            measured_integrity="N/A", restricted_sid_count=0)

    def spawn(self, binding, *, context: SpawnContext, stdout_path: str,
              stderr_path: str, work_dir: str) -> SpawnControl:
        if os.geteuid() != 0:
            raise SpawnFailed("REQUIRES_ROOT", {"detail": "dedicated uid needs root"})
        if self.uid == os.geteuid():
            raise SpawnFailed("PRINCIPAL_NOT_SEPARATED", {"detail": "same uid"})
        cg_root = self.cgroup_probe._mount()
        cg_path = os.path.join(cg_root, f"ah30-{context.launch_id}")
        try:
            os.mkdir(cg_path)
            Path(os.path.join(cg_path, "pids.max")).write_text("32")
        except OSError as exc:
            raise SpawnFailed("CGROUP_UNAVAILABLE", {"error": str(exc)})
        try:
            return self._spawn(binding, context, stdout_path, stderr_path,
                               uid=self.uid, gid=self.gid, cgroup_path=cg_path)
        except Exception:
            try:
                os.rmdir(cg_path)
            except OSError:
                pass
            raise


class LinuxSystemdScopeBackend(PosixProcessBackend):
    backend_id = "linux-systemd-scope"

    def probe(self) -> BackendCapability:
        host = self.measure_host_identity()
        sd = systemd_run_probe()
        return BackendCapability(
            backend_id=self.backend_id, supported=False, code=sd["code"],
            detail=sd["detail"], platform="linux",
            lifecycle_control="SYSTEMD_SCOPE", is_sandbox=False,
            real_principal_available=False, measured_sid=host["sid"],
            measured_integrity="N/A", restricted_sid_count=0)

    def spawn(self, binding, *, context: SpawnContext, stdout_path: str,
              stderr_path: str, work_dir: str) -> SpawnControl:
        raise SpawnFailed("SYSTEMD_SCOPE_NOT_APPROVED",
                          {"detail": "systemd scope execution is gated to a dedicated environment"})
