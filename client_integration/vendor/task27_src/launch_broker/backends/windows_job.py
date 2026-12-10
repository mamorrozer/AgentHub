"""Windows backend: real suspended CreateProcess + Job Object lifecycle.

This is same-user TEST_ONLY.  A Job Object is lifecycle control, not a
filesystem/network sandbox; the fact records that claim explicitly.
"""
from __future__ import annotations

import os
import time

from ..binding import (check_executable_hash, validate_cwd,
                       validate_executable_path)
from ..facts import SEAL, make_observation
from ..isolation import (CLAIM_PROCESS_LIFECYCLE_ONLY, MODE_TEST_ONLY_SAME_USER,
                         MODE_TEST_ONLY_SAME_USER as SAME_USER)
from .base import (BackendCapability, ExitStatus, ProcessBackend, SpawnContext,
                   SpawnControl)
from . import winapi


class SpawnFailed(Exception):
    def __init__(self, code: str, detail: dict):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class ExecutorMismatch(SpawnFailed):
    pass


class WindowsSpawnControl(SpawnControl):
    def __init__(self, spawn: winapi.WinSpawn, *, observation, stdout_path: str,
                 stderr_path: str, timeout_seconds: int, output_limit: int = 4 * 1024 * 1024):
        self.spawn = spawn
        self.observation = observation
        self.pid = spawn.pid
        self.stdout_path = stdout_path
        self.stderr_path = stderr_path
        self.timeout_seconds = timeout_seconds
        self._closed = False
        self._result: ExitStatus | None = None
        self._stdout_reader = None
        self._stderr_reader = None
        if spawn.stdout_read and spawn.stdout_read.value:
            self._stdout_reader = winapi.PipeReader(
                spawn.stdout_read, stdout_path, output_limit)
            self._stdout_reader.start()
        if spawn.stderr_read and spawn.stderr_read.value:
            self._stderr_reader = winapi.PipeReader(
                spawn.stderr_read, stderr_path, output_limit)
            self._stderr_reader.start()

    def wait(self, timeout_seconds: float | None = None) -> ExitStatus:
        if self._result is not None:
            return self._result
        started = time.monotonic()
        timeout = self.timeout_seconds if timeout_seconds is None else float(timeout_seconds)
        timed_out = False
        if not winapi.wait_process(self.spawn.process, int(timeout * 1000)):
            timed_out = True
            self.terminate_tree("TIMEOUT")
            winapi.wait_process(self.spawn.process, 2000)
        exit_code = 124 if timed_out else winapi.get_exit_code(self.spawn.process)
        active, empty, source = self.tree_state()
        if not empty and not timed_out:
            self.terminate_tree("TREE_LEAK")
            active, empty, source = self.tree_state()
        for reader in (self._stdout_reader, self._stderr_reader):
            if reader is not None:
                reader.join(timeout=5.0)
        duration_ms = int((time.monotonic() - started) * 1000)
        self._result = ExitStatus(
            exit_code=exit_code,
            timed_out=timed_out,
            tree_empty=empty,
            tree_active_processes=active,
            tree_source=source,
            duration_ms=duration_ms,
        )
        return self._result

    def terminate_tree(self, reason: str) -> None:
        try:
            winapi.terminate_job(self.spawn.job, 1)
        except OSError:
            if winapi.is_process_alive(self.spawn.process):
                winapi.kernel32.TerminateProcess(self.spawn.process, 1)
        for _ in range(40):
            active = winapi.job_active_processes(self.spawn.job)
            if active == 0:
                break
            time.sleep(0.05)

    def tree_state(self) -> tuple[int, bool, str]:
        try:
            active = winapi.job_active_processes(self.spawn.job)
            return active, active == 0, "JOB_OBJECT_BASIC_ACCOUNTING"
        except OSError:
            alive = winapi.live_descendants(self.pid)
            return len(alive) + (1 if winapi.is_process_alive(self.spawn.process) else 0), \
                not alive and not winapi.is_process_alive(self.spawn.process), \
                "TOOLHELP32_FALLBACK"

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if winapi.is_process_alive(self.spawn.process):
                self.terminate_tree("CLOSE")
        except OSError:
            pass
        for reader in (self._stdout_reader, self._stderr_reader):
            if reader is None:
                continue
            if reader.is_alive():
                reader.join(timeout=2.0)
            try:
                if reader.handle and reader.handle.value:
                    winapi.kernel32.CloseHandle(reader.handle)
                    reader.handle = winapi.HANDLE()
            except OSError:
                pass
        # The pipe handles were transferred to os.fdopen inside PipeReader; it
        # closes them when the reader thread exits.  Only the process and Job
        # handles are owned here.
        for handle in (self.spawn.process, self.spawn.job):
            try:
                if handle:
                    winapi.kernel32.CloseHandle(handle)
            except OSError:
                pass

    def has_live_process(self) -> bool:
        return winapi.is_process_alive(self.spawn.process)


class WindowsJobBackend(ProcessBackend):
    backend_id = "windows-job"
    platform = "windows"

    def __init__(self, *, job_kill_on_close: bool = True, active_limit: int = 16,
                 output_limit: int = 4 * 1024 * 1024):
        self.job_kill_on_close = job_kill_on_close
        self.active_limit = active_limit
        self.output_limit = output_limit
        self._last_probe = None

    def probe(self) -> BackendCapability:
        job = winapi.probe_job_lifecycle(self.active_limit)
        host = winapi.measure_current_process()
        self._last_probe = job
        return BackendCapability(
            backend_id=self.backend_id,
            supported=bool(job["supported"]),
            code=job["code"], detail=job["detail"], platform="windows",
            lifecycle_control="JOB_OBJECT",
            is_sandbox=False,
            real_principal_available=False,
            measured_sid=host["sid"],
            measured_integrity=host["integrity"],
            restricted_sid_count=host["restricted_sid_count"],
        )

    def measure_host_identity(self) -> dict:
        host = winapi.measure_current_process()
        host["platform"] = "windows"
        return host

    def resolve_executor(self, mode: str, account: str | None = None) -> dict:
        host = winapi.measure_current_process()
        if mode in (MODE_TEST_ONLY_SAME_USER, "LOCAL_TRUSTED_OWNER"):
            return {**host, "principal_source": "MEASURED_CURRENT_TOKEN",
                    "account_exists": True}
        probe = winapi.probe_account(account or "")
        return {
            "sid": probe.get("sid", ""),
            "username": probe.get("username"),
            "integrity": "NOT_MEASURED",
            "token_type": "NOT_MEASURED",
            "session_id": 0,
            "appcontainer": False,
            "restricted_sid_count": 0,
            "principal_source": "MEASURED_ACCOUNT_LOOKUP",
            "account_exists": bool(probe.get("exists")),
        }

    def prepare_launch_token(self, binding, context) -> tuple[object | None, dict]:
        """Hook for hardened/dedicated-token subclasses."""
        return None, {}

    def release_launch_token(self, token) -> None:
        if token:
            try:
                winapi.kernel32.CloseHandle(token)
            except OSError:
                pass

    def spawn(self, binding, *, context: SpawnContext, stdout_path: str,
              stderr_path: str, work_dir: str) -> SpawnControl:
        validate_cwd(binding.cwd, must_exist=True)
        validate_executable_path(binding.executable_path, must_exist=True)
        check_executable_hash(binding.executable_path, binding.executable_sha256)
        pinned = winapi.open_executable_pinned(binding.executable_path)
        token, token_detail = self.prepare_launch_token(binding, context)
        if token_detail.get("blocked"):
            winapi.kernel32.CloseHandle(pinned)
            raise SpawnFailed(token_detail["blocked"], token_detail)
        try:
            spawn, detail = winapi.create_process(
                argv=list(binding.argv), env_pairs=list(binding.env),
                cwd=binding.cwd, stdout_path=stdout_path,
                stderr_path=stderr_path,
                job_kill_on_close=context.job_kill_on_close,
                active_limit=self.active_limit,
                token=token,
                executable_handle=pinned,
            )
        finally:
            self.release_launch_token(token)
            winapi.kernel32.CloseHandle(pinned)
        if spawn is None:
            code = detail.get("code", "SPAWN_FAILED")
            if token_detail.get("blocked"):
                code = token_detail["blocked"]
            raise SpawnFailed(code, detail)
        child = spawn.identity
        if child["sid"] != binding.executor_sid:
            try:
                winapi.terminate_job(spawn.job, 3)
                winapi.wait_process(spawn.process, 2000)
            finally:
                winapi.kernel32.CloseHandle(spawn.stdout_read)
                winapi.kernel32.CloseHandle(spawn.stderr_read)
                winapi.kernel32.CloseHandle(spawn.process)
                winapi.kernel32.CloseHandle(spawn.job)
            raise ExecutorMismatch("EXECUTOR_TOKEN_SID_MISMATCH",
                                   {"expected": binding.executor_sid,
                                    "measured": child["sid"]})
        observation = None
        try:
            observation = make_observation(
                seal=SEAL,
                launch_id=context.launch_id,
                grant_id=context.grant_id,
                attempt_id=context.attempt_id,
                pid=spawn.pid,
                process_start_time_utc=spawn.process_start_time_utc,
                process_creation_filetime=spawn.creation_ticks,
                executor_token_sid=child["sid"],
                executor_integrity_level=child["integrity"],
                executor_token_type=child["token_type"],
                executor_session_id=child["session_id"],
                executor_appcontainer=bool(child["appcontainer"]),
                executor_restricted_sid_count=child["restricted_sid_count"],
                executor_image_path=spawn.image_path,
                job_name=f"AH30-{context.launch_id}",
                job_active_process_limit=spawn.job_active_limit,
                job_limit_flags=spawn.job_flags,
                job_kill_on_close=spawn.job_kill_on_close,
                backend_id=self.backend_id,
                observation_source="OS_HANDLE",
                execution_mode=context.execution_mode,
                isolation_claim=context.isolation_claim,
                evidence_grade="OS_MEASURED",
                test_only=(context.execution_mode != "LOCAL_TRUSTED_OWNER"),
                started=True,
                not_started_reason="",
                host_instance_id=context.host_instance_id,
            )
        except Exception:
            try:
                winapi.terminate_job(spawn.job, 4)
                winapi.wait_process(spawn.process, 2000)
            finally:
                for handle in (spawn.stdout_read, spawn.stderr_read,
                               spawn.process, spawn.job):
                    if handle:
                        winapi.kernel32.CloseHandle(handle)
            raise
        return WindowsSpawnControl(
            spawn, observation=observation, stdout_path=stdout_path,
            stderr_path=stderr_path, timeout_seconds=context.timeout_seconds,
            output_limit=self.output_limit)

    def reattach(self, launch_row: dict, *, context: SpawnContext) -> SpawnControl:
        process = winapi.open_process_for_reattach(
            int(launch_row["pid"]), int(launch_row["creation_ticks"]))
        job, flags = winapi.create_job(kill_on_close=False,
                                       active_limit=self.active_limit)
        try:
            winapi.assign_process_to_job(job, process)
        except OSError:
            winapi.kernel32.CloseHandle(process)
            winapi.kernel32.CloseHandle(job)
            raise
        return WindowsReattachedControl(
            process=process, job=job, pid=int(launch_row["pid"]),
            stdout_path=launch_row["stdout_path"],
            stderr_path=launch_row["stderr_path"],
            timeout_seconds=int(launch_row["timeout_seconds"]))


class WindowsReattachedControl(SpawnControl):
    def __init__(self, *, process, job, pid: int, stdout_path: str,
                 stderr_path: str, timeout_seconds: int):
        self.process = process
        self.job = job
        self.pid = pid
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
        timed_out = not winapi.wait_process(self.process, int(timeout * 1000))
        if timed_out:
            self.terminate_tree("TIMEOUT_REATTACH")
            winapi.wait_process(self.process, 2000)
        exit_code = 124 if timed_out else winapi.get_exit_code(self.process)
        active, empty, source = self.tree_state()
        if not empty and not timed_out:
            self.terminate_tree("TREE_LEAK_REATTACH")
            active, empty, source = self.tree_state()
        self._result = ExitStatus(
            exit_code=exit_code, timed_out=timed_out, tree_empty=empty,
            tree_active_processes=active, tree_source=source + "_REATTACH",
            duration_ms=int((time.monotonic() - started) * 1000))
        return self._result

    def terminate_tree(self, reason: str) -> None:
        try:
            winapi.terminate_job(self.job, 1)
        except OSError:
            winapi.kernel32.TerminateProcess(self.process, 1)
        for _ in range(40):
            if winapi.job_active_processes(self.job) == 0:
                break
            time.sleep(0.05)

    def tree_state(self) -> tuple[int, bool, str]:
        try:
            active = winapi.job_active_processes(self.job)
            return active, active == 0, "JOB_OBJECT"
        except OSError:
            alive = winapi.live_descendants(self.pid)
            live = 1 if winapi.is_process_alive(self.process) else 0
            return len(alive) + live, not alive and live == 0, "TOOLHELP32"

    def close(self) -> None:
        for handle in (self.process, self.job):
            try:
                if handle:
                    winapi.kernel32.CloseHandle(handle)
            except OSError:
                pass
