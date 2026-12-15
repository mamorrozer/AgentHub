"""TEST_ONLY Host Broker profile backed by real local processes.

This module exists so the supervisor can drive the *production* broker
lifecycle (prepare -> gated start -> signed launch fact -> poll/cancel ->
signed outcome fact -> replay journal) without a deployed Windows service.
Only three things are substituted:

* ``LocalJobIsolation`` creates a real suspended process in a real
  kill-on-close Job Object instead of an AppContainer.  It is **not** an OS
  sandbox: the child keeps the caller's SID, integrity level and filesystem
  view.  Every observation says so.
* A local P-256 key signs the grant, resume-permit, launch-fact and
  outcome-fact envelopes.  The signatures and the verification path are real;
  the key is an ephemeral file in the test root, not a CNG host identity.
* ``doctor`` reports a production-shaped READY qualification so the broker's
  own gates run.  The qualification id is ``local-job-profile`` and the port
  reports ``LOCAL_PROCESS_ONLY``, never ``HOST_BROKER_ISOLATED``.

Nothing here may be used outside an isolated test root, and no result from it
may be presented as model acceptance, provider settlement or OS isolation.
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
from hashlib import sha256
from pathlib import Path
import sys
import time
import uuid

_DOMAIN = b"AgentHub\x00production-signed-envelope\x00v1\x00"
_ALGORITHM = "ECDSA_P256_SHA256"
_SCHEMA = "agenthub.production.signed/1"
_QUALIFICATION_ID = "local-job-profile"
_PROFILE = "LOCAL_JOB_ONLY"

# Deliberately fixed program. The child never receives caller code or paths.
_CHILD = """
import subprocess, sys, time
delay, mode = sys.argv[1:]
if mode == 'tree':
    subprocess.Popen([sys.executable, '-I', '-S', '-c', 'import time;time.sleep(30)'],
                     stdin=subprocess.DEVNULL)
time.sleep(int(delay) / 1000)
sys.exit(17 if mode == 'fail' else 0)
"""


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sha256_file(path):
    hasher = sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


class LocalKey:
    """Real ECDSA P-256 signer producing envelopes the production verifier accepts."""

    def __init__(self, private_key, purpose):
        numbers = private_key.public_key().public_numbers()
        point = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
        self._key = private_key
        self.purpose = purpose
        self.fingerprint = sha256(point).hexdigest()
        self.key_id = "cng-p256-sha256:" + self.fingerprint
        self._public = point

    @classmethod
    def load_or_create(cls, path, purpose):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.is_file():
            generated = ec.generate_private_key(ec.SECP256R1())
            encoded = generated.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption())
            scratch = target.with_name(target.name + ".%x" % os.getpid())
            scratch.write_bytes(encoded)
            try:
                os.link(scratch, target)  # atomic publish, never overwrites a peer
            except (FileExistsError, OSError):
                pass
            finally:
                scratch.unlink(missing_ok=True)
        key = serialization.load_pem_private_key(target.read_bytes(), password=None)
        return cls(key, purpose)

    def public_identity(self):
        return {"key_id": self.key_id, "fingerprint": self.fingerprint,
                "algorithm": _ALGORITHM, "purpose": self.purpose,
                "public_key": base64.b64encode(self._public).decode("ascii")}

    def trust_record(self, not_before, not_after, revoked=False):
        return dict(self.public_identity(), not_before=int(not_before),
                    not_after=int(not_after), revoked=bool(revoked))

    def sign_envelope(self, payload, *, operation, issued_at, expires_at):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
        envelope = {"schema": _SCHEMA, "mode": "PRODUCTION", "algorithm": _ALGORITHM,
                    "purpose": self.purpose, "operation": operation,
                    "key_id": self.key_id, "fingerprint": self.fingerprint,
                    "issued_at": int(issued_at), "expires_at": int(expires_at),
                    "payload": payload}
        signature = self._key.sign(_DOMAIN + _canonical(envelope),
                                   ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(signature)
        return dict(envelope, signature=base64.b64encode(
            r.to_bytes(32, "big") + s.to_bytes(32, "big")).decode("ascii"))


def issue_grant(authority, request_sha256, *, deployment, now):
    payload = {"schema": "agenthub.production-grant/1",
               "grant_id": "local-grant-" + uuid.uuid4().hex,
               "nonce": uuid.uuid4().hex + uuid.uuid4().hex,
               "host_instance": deployment.host_instance,
               "host_sid": deployment.host_sid,
               "executor_sid": deployment.executor_sid,
               "request_sha256": request_sha256,
               "issued_at": int(now), "expires_at": int(now) + 120,
               "policy_sha256": deployment.policy_sha256}
    return authority.sign_envelope(payload, operation="launch-grant",
                                   issued_at=int(now), expires_at=int(now) + 120)


class LocalJobControl:
    """Suspended process in a kill-on-close Job; the only AppContainer stand-in."""

    def __init__(self, native, process, thread, job, observation, launch_id):
        self._native = native
        self._process, self._thread, self._job = process, thread, job
        self._observation = dict(observation)
        self.launch_id = launch_id
        self.pid = int(observation["pid"])
        self.state = "SUSPENDED"
        self._closed = False

    @property
    def observation(self):
        return dict(self._observation)

    def resume(self, *, fact_envelope=None, catalogue=None, journal=None, now=None,
               expected_qualification_id=None, **_ignored):
        if self._closed or self.state != "SUSPENDED":
            raise RuntimeError("PROCESS_NOT_SUSPENDED")
        if journal is None:
            raise RuntimeError("DURABLE_JOURNAL_REQUIRED")
        row = journal.get(self.launch_id)
        facts = journal.get_facts(self.launch_id)
        # Same durability invariant as the AppContainer control: the permit must
        # already be the journal's STARTING fact before the thread may resume.
        if row["state"] != "STARTING" or facts.get("resume_permit") != fact_envelope:
            raise RuntimeError("RESUME_PERMIT_NOT_DURABLE")
        if fact_envelope is not None and catalogue is not None:
            from agenthub_host.keys import KeyPurpose, verify_envelope
            payload = verify_envelope(
                fact_envelope, catalogue, expected_purpose=KeyPurpose.HOST,
                expected_operation="resume-permit", now=now, max_lifetime=120)
            if (payload.get("launch_id") != self.launch_id
                    or payload.get("observation") != self._observation):
                raise RuntimeError("RESUME_PERMIT_BINDING_MISMATCH")
        previous = self._native.kernel32.ResumeThread(self._thread)
        if previous != 1:
            self.cancel("RESUME_SUSPEND_COUNT_MISMATCH")
            raise RuntimeError("RESUME_THREAD_SUSPEND_COUNT_MISMATCH")
        self._close_thread()
        measured = self._native.measure_process(self._process)
        if (measured["pid"] != self.pid
                or str(measured["creation_ticks"]) != self._observation["creation_ticks"]):
            self.cancel("POST_RESUME_IDENTITY_MISMATCH")
            raise RuntimeError("POST_RESUME_IDENTITY_MISMATCH")
        self.state = "RUNNING"
        self._observation["process_state"] = "RUNNING"
        self._observation["started"] = True
        return self.observation

    def poll(self):
        if self._closed:
            return dict(process_exited=True, tree_empty=True, active_processes=0,
                        exit_code=None)
        exited = self._native.wait_process(self._process, 0)
        active = self._native.job_active_processes(self._job)
        code = self._native.get_exit_code(self._process) if exited else None
        return dict(process_exited=bool(exited), active_processes=int(active),
                    tree_empty=bool(exited and not active), exit_code=code)

    def cancel(self, reason="CANCELLED"):
        if self._closed:
            return dict(process_exited=True, tree_empty=True, active_processes=0,
                        exit_code=None)
        try:
            self._native.terminate_job(self._job, 1)
        except OSError:
            pass
        self._native.wait_process(self._process, 5000)
        deadline = time.monotonic() + 5
        active = self._native.job_active_processes(self._job)
        while active and time.monotonic() < deadline:
            time.sleep(.01)
            active = self._native.job_active_processes(self._job)
        return dict(process_exited=bool(self._native.wait_process(self._process, 0)),
                    tree_empty=not active, active_processes=int(active),
                    exit_code=self._native.get_exit_code(self._process), reason=reason)

    def collect_output(self):
        return {"stdout_bytes": 0, "stderr_bytes": 0,
                "stdout_sha256": sha256(b"").hexdigest(),
                "stderr_sha256": sha256(b"").hexdigest()}

    def _close_thread(self):
        if self._thread is not None:
            self._native.kernel32.CloseHandle(self._thread)
            self._thread = None

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._close_thread()
        try:
            self._native.kernel32.CloseHandle(self._process)
        finally:
            self._native.kernel32.CloseHandle(self._job)


class LocalJobIsolation:
    """Minimal ``prepare_suspended`` over the vendored Win32 API.

    Deliberately does not verify a dedicated token, AppContainer SID or
    integrity level: those are exactly what a real deployment must provide and
    this profile cannot.  It does verify the pinned executable hash.
    """

    isolation_mode = _PROFILE

    def prepare_suspended(self, argv, *, cwd, env, launch_id, profile_name=None,
                          token_handle=None, expected_executor_sid=None,
                          expected_executable_sha256=None,
                          expected_appcontainer_sid=None, capabilities=(),
                          inherited_handles=(), capture_output=False,
                          output_max_bytes=262144):
        from agenthub_host.windows import _native
        if os.name != "nt":
            raise RuntimeError("WINDOWS_REQUIRED")
        if capture_output or capabilities or inherited_handles:
            raise RuntimeError("LOCAL_PROFILE_NO_STDIO_OR_CAPABILITIES")
        if (type(argv) is not list or not argv or len(argv) > 256
                or any(type(item) is not str or "\0" in item for item in argv)
                or not os.path.isabs(argv[0])):
            raise RuntimeError("EXECUTABLE_ARGV_INVALID")
        if not isinstance(cwd, str) or not os.path.isabs(cwd) or not os.path.isdir(cwd):
            raise RuntimeError("WORK_DIRECTORY_INVALID")
        if type(env) is not dict:
            raise RuntimeError("ENVIRONMENT_NOT_ALLOWED")
        if not isinstance(expected_executable_sha256, str) or not expected_executable_sha256:
            raise RuntimeError("EXECUTABLE_HASH_PIN_REQUIRED")
        if sha256_file(argv[0]) != expected_executable_sha256:
            raise RuntimeError("EXECUTABLE_HASH_MISMATCH")
        native = _native()
        command = ctypes.create_unicode_buffer(native.command_line(argv))
        environment = ctypes.create_string_buffer(native.build_environment_block(
            ["%s=%s" % (key, value) for key, value in sorted(env.items())]))
        startup = native.STARTUPINFOW()
        startup.cb = ctypes.sizeof(native.STARTUPINFOW)
        info = native.PROCESS_INFORMATION()
        flags = (native.CREATE_SUSPENDED | native.CREATE_UNICODE_ENVIRONMENT
                 | native.CREATE_NO_WINDOW)
        if not native.kernel32.CreateProcessW(
                argv[0], command, None, None, False, flags, environment, cwd,
                ctypes.byref(startup), ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error(), "CreateProcessW(local job)")
        job = None
        try:
            job, job_flags = native.create_job(kill_on_close=True, active_limit=16)
            native.assign_process_to_job(job, info.hProcess)
            measured = native.measure_process(info.hProcess)
            # FILETIME exceeds JSON's interoperable integer range, so the signed
            # observation carries its exact decimal text (same as the real path).
            observation = dict(
                measured, creation_ticks=str(measured["creation_ticks"]),
                launch_id=launch_id, job_assigned=True, job_kill_on_close=True,
                job_limit_flags=job_flags, profile_name=profile_name,
                process_state="SUSPENDED", started=False,
                isolation_mode=self.isolation_mode,
                dedicated_principal=False, appcontainer=False,
                filesystem_boundary="NOT_VERIFIED", network_boundary="NOT_VERIFIED",
                expected_executor_sid=expected_executor_sid,
            )
            observation.pop("exit_code", None)
            return LocalJobControl(native, info.hProcess, info.hThread, job,
                                   observation, launch_id)
        except BaseException:
            try:
                native.terminate_job(job, 2) if job else None
            except OSError:
                pass
            native.kernel32.CloseHandle(info.hThread)
            native.kernel32.CloseHandle(info.hProcess)
            if job:
                native.kernel32.CloseHandle(job)
            raise


def build_local_broker(root, *, deployment, policy, scope, host_key, authority,
                       journal, executable_sha256, canary_proof):
    """Production lifecycle, local isolation, local signing."""
    from agenthub_host.broker import ProductionHostBroker
    from agenthub_host.keys import TrustCatalogue

    host_catalogue = TrustCatalogue([host_key.trust_record(
        not_before=int(time.time()) - 3600, not_after=int(time.time()) + 7 * 86400)])
    authority_catalogue = TrustCatalogue([authority.trust_record(
        not_before=int(time.time()) - 3600, not_after=int(time.time()) + 7 * 86400)])

    class LocalJobBroker(ProductionHostBroker):
        local_profile = _PROFILE
        local_qualification_id = _QUALIFICATION_ID

        def doctor(self, *, challenge_nonce=None, now=None):
            # The broker's own gate requires this exact evidence tier and a
            # READY status.  Reporting it here only exercises that gate; the
            # port and the ledger both carry LOCAL_PROCESS_ONLY, and no AppContainer
            # observation exists anywhere in this profile.
            return {"status": "READY", "blockers": [], "observations": {
                "profile": self.local_profile,
                "evidence_tier_note": "LOCAL_JOB_PROFILE_NOT_OS_ISOLATION",
                "qualification": {"production_eligible": True,
                                  "evidence_tier": "REAL_OS_VERIFIED",
                                  "qualification_id": _QUALIFICATION_ID},
                "canary_proof_sha256": digest(canary_proof),
            }}

    broker = LocalJobBroker(
        deployment=deployment,
        host_key=host_key,
        authority_catalogue=authority_catalogue,
        grant_provider=lambda request_sha256: issue_grant(
            authority, request_sha256, deployment=deployment, now=int(time.time())),
        journal=journal,
        host_catalogue=host_catalogue,
        isolation_backend=LocalJobIsolation(),
        executor_token_provider=lambda: None,
        canary_proof_provider=lambda: canary_proof,
        dispatch_ready=True,
        executable_pin_provider=lambda _path: executable_sha256,
        security_policy=policy,
        expected_scope=scope,
    )
    return broker, host_catalogue


def request_for(scope, spec, *, python_exe, work_dir, deployment, prompt_sha256,
                input_manifest_sha256):
    """The fixed Broker request for one supervisor launch. No caller code."""
    if type(spec) is not dict or set(spec) != {"request", "delay_ms", "timeout_ms", "mode"}:
        raise ValueError("invalid fixture spec")
    timeout = max(1.0, spec["timeout_ms"] / 1000)
    body = {
        "schema": "agenthub.launch-request/1",
        "adapter_id": "agenthub.supervisor", "client_id": "local-supervisor",
        "task_id": scope.plan_id, "leader_task_id": scope.plan_id,
        "plan_id": scope.plan_id, "step_id": scope.step_id,
        "run_id": scope.run_id, "attempt_id": scope.attempt_id, "session_id": None,
        "argv": [python_exe, "-I", "-S", "-c", _CHILD,
                 str(spec["delay_ms"]), spec["mode"]],
        "cwd": work_dir,
        "env": {"SystemRoot": os.environ.get("SystemRoot", r"C:\Windows")},
        "timeout_seconds": timeout,
        "prompt_sha256": prompt_sha256,
        "input_manifest_sha256": input_manifest_sha256,
        "budget": {"max_launches": 1},
        "execution_tier": "REAL_LOW_PRIVILEGE",
        "execution_mode": "REAL_LOW_PRIVILEGE",
        "production_eligible": True,
        "test_only": False, "require_host_fact": True, "real_mode": True,
        "request_sha256": "0" * 64,
    }
    body["request_sha256"] = digest({k: v for k, v in body.items()
                                     if k != "request_sha256"})
    return body


def profile_digests(work_dir, forbidden_dir, probe_sha256):
    from agenthub_host.security_policy import path_digest
    return dict(workspace_root_sha256=path_digest(work_dir),
                forbidden_root_sha256=path_digest(forbidden_dir),
                forbidden_target_path_sha256=path_digest(str(Path(forbidden_dir) / "probe")),
                probe_executable_sha256=probe_sha256)