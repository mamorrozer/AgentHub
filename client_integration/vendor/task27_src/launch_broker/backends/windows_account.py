"""Windows dedicated low-privilege account backend (interface + guarded launch).

No account is created by this build.  ``credential_provider`` must be supplied
by an approved deployment secret store; without it the backend is BLOCKED and
REAL mode is refused by policy anyway.  The account SID always comes from
``LookupAccountNameW``, never from a fixture.
"""
from __future__ import annotations

from typing import Callable

from ..binding import (check_executable_hash, validate_cwd,
                       validate_executable_path)
from .base import BackendCapability, SpawnContext
from .windows_job import WindowsJobBackend, SpawnFailed
from . import winapi


class WindowsDedicatedAccountBackend(WindowsJobBackend):
    backend_id = "windows-dedicated-account"

    def __init__(self, *, account: str,
                 credential_provider: Callable[[str], str | None] | None = None,
                 job_kill_on_close: bool = True, active_limit: int = 16,
                 output_limit: int = 4 * 1024 * 1024):
        super().__init__(job_kill_on_close=job_kill_on_close,
                         active_limit=active_limit, output_limit=output_limit)
        self.account = account
        self.credential_provider = credential_provider
        self._token_override = None

    def probe(self) -> BackendCapability:
        job = winapi.probe_job_lifecycle(self.active_limit)
        host = winapi.measure_current_process()
        account = winapi.probe_account(self.account)
        supported = bool(account["exists"]) and self.credential_provider is not None
        if not account["exists"]:
            code, detail = "EXECUTOR_ACCOUNT_ABSENT", f"account {self.account!r} not found"
        elif self.credential_provider is None:
            code, detail = "CREDENTIAL_UNAVAILABLE", "no sealed credential provider"
        else:
            code, detail = "ACCOUNT_BACKEND_GUARDED", "account and credential provider present"
        return BackendCapability(
            backend_id=self.backend_id,
            supported=bool(job["supported"]) and supported,
            code=code, detail=detail, platform="windows",
            lifecycle_control="JOB_OBJECT+DEDICATED_TOKEN",
            is_sandbox=False,
            real_principal_available=bool(account["exists"]),
            measured_sid=host["sid"],
            measured_integrity=host["integrity"],
            restricted_sid_count=0,
        )

    def resolve_executor(self, mode: str, account: str | None = None) -> dict:
        probe = winapi.probe_account(account or self.account)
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
        token = self._token_override
        self._token_override = None
        if token is None:
            return None, {"blocked": "CREDENTIAL_UNAVAILABLE"}
        return token, {}

    def spawn(self, binding, *, context: SpawnContext, stdout_path: str,
              stderr_path: str, work_dir: str):
        validate_cwd(binding.cwd, must_exist=True)
        validate_executable_path(binding.executable_path, must_exist=True)
        check_executable_hash(binding.executable_path, binding.executable_sha256)
        if self.credential_provider is None:
            raise SpawnFailed("CREDENTIAL_UNAVAILABLE",
                              {"stage": "BEFORE_LOGON"})
        password = self.credential_provider(self.account)
        if not password:
            raise SpawnFailed("CREDENTIAL_UNAVAILABLE",
                              {"stage": "BEFORE_LOGON"})
        try:
            token = winapi.logon_user(self.account, password)
        except OSError as exc:
            raise SpawnFailed("LOGON_FAILED", {"stage": "LOGON", "error": str(exc)})
        try:
            self._token_override = token
            return super().spawn(binding, context=context,
                                 stdout_path=stdout_path,
                                 stderr_path=stderr_path, work_dir=work_dir)
        finally:
            if self._token_override:
                winapi.kernel32.CloseHandle(self._token_override)
                self._token_override = None
