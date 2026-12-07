"""Windows hardened-token backend: restricted token + low integrity + Job.

Still same-user (restricted tokens do not change the user SID), therefore
TEST_ONLY.  If Windows refuses ``CreateProcessAsUser`` (e.g. missing
SeAssignPrimaryTokenPrivilege), the backend returns a stable BLOCKED code and
never starts the worker.
"""
from __future__ import annotations

from .base import BackendCapability, SpawnContext
from .windows_job import WindowsJobBackend, SpawnFailed
from . import winapi


class WindowsRestrictedTokenBackend(WindowsJobBackend):
    backend_id = "windows-restricted-token"

    def __init__(self, *, job_kill_on_close: bool = True, active_limit: int = 16,
                 output_limit: int = 4 * 1024 * 1024):
        super().__init__(job_kill_on_close=job_kill_on_close,
                         active_limit=active_limit, output_limit=output_limit)
        self._token_error = None

    def probe(self) -> BackendCapability:
        job = winapi.probe_job_lifecycle(self.active_limit)
        host = winapi.measure_current_process()
        try:
            token, info = winapi.create_restricted_token(low_integrity=True)
            winapi.kernel32.CloseHandle(token)
            restricted = info["restricted_sid_count"]
            integrity = info["integrity"]
            supported = True
            detail = "restricted token created; low-integrity set=%s" % info["integrity_set"]
            code = "RESTRICTED_TOKEN_AVAILABLE"
        except OSError as exc:
            restricted = 0
            integrity = host["integrity"]
            supported = False
            code = "RESTRICTED_TOKEN_UNAVAILABLE"
            detail = str(exc)
            self._token_error = detail
        return BackendCapability(
            backend_id=self.backend_id,
            supported=bool(job["supported"]) and supported,
            code=code if supported else "RESTRICTED_TOKEN_UNAVAILABLE",
            detail=detail,
            platform="windows",
            lifecycle_control="JOB_OBJECT+RESTRICTED_TOKEN",
            is_sandbox=False,
            real_principal_available=False,
            measured_sid=host["sid"],
            measured_integrity=integrity,
            restricted_sid_count=restricted,
        )

    def prepare_launch_token(self, binding, context) -> tuple[object | None, dict]:
        try:
            token, info = winapi.create_restricted_token(low_integrity=True)
        except OSError as exc:
            return None, {"blocked": "RESTRICTED_TOKEN_UNAVAILABLE", "detail": str(exc)}
        if info["sid"] != binding.executor_sid:
            winapi.kernel32.CloseHandle(token)
            return None, {"blocked": "EXECUTOR_TOKEN_SID_MISMATCH",
                          "detail": "restricted token user SID differs from the Grant"}
        return token, {"restricted_sid_count": info["restricted_sid_count"],
                       "integrity": info["integrity"],
                       "integrity_set": info["integrity_set"]}
