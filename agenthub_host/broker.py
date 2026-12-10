"""Lifecycle-shaped production preflight and two-phase isolated execution broker.

This module is not a fallback execution path. Without a pinned deployment,
CNG Host key, pinned Authority/Host trust, authenticated dispatch, dedicated
executor token, and verified file/network canary proof, all execution remains
fail-closed ``BLOCKED``.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import re
import threading
import time
import uuid

from .keys import CngKeyProvider, KeyPurpose, TrustCatalogue
from .protocol import (
    LAUNCH_FACT_SCHEMA,
    OUTCOME_FACT_SCHEMA,
    SecurityError,
    digest,
    validate_request,
    verify_grant,
)
from .state import StateError
from .windows import (
    WindowsHostBlocked,
    WindowsIsolationBackend,
    measure_current_process,
    measure_service,
)

_NONCE_RE = re.compile(r'^[A-Za-z0-9_-]{32,128}$')
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')


@dataclass(frozen=True)
class Deployment:
    host_instance: str
    host_sid: str
    executor_sid: str
    service_name: str
    profile_name: str

    def __post_init__(self):
        for field in ('host_instance', 'service_name', 'profile_name'):
            value = getattr(self, field)
            if type(value) is not str or not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', value):
                raise ValueError('invalid public deployment identity: ' + field)
        for field in ('host_sid', 'executor_sid'):
            value = getattr(self, field)
            if type(value) is not str or not re.fullmatch(r'S-1-\d+(?:-\d+)+', value):
                raise ValueError('invalid deployment SID: ' + field)
        if self.host_sid == self.executor_sid:
            raise ValueError('dedicated Host and Executor SIDs must differ')

    @classmethod
    def from_dict(cls, value):
        if type(value) is not dict or set(value) != set(cls.__dataclass_fields__):
            raise ValueError('deployment accepts only pinned public identity fields')
        return cls(**value)

    @property
    def policy_sha256(self):
        return digest(dict(schema='agenthub.pending-windows-deployment/1', **asdict(self)))


def _sanitize_observations(value):
    if isinstance(value, dict):
        return {k: _sanitize_observations(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_observations(v) for v in value]
    if type(value) is int and abs(value) > 2**53 - 1:
        return str(value)
    return value


class ProductionHostBroker:
    is_host_broker = True
    test_only = False

    def __init__(
        self,
        *,
        deployment=None,
        host_key=None,
        authority_catalogue=None,
        grant_provider=None,
        journal=None,
        host_catalogue=None,
        isolation_backend=None,
        executor_token_provider=None,
        canary_proof_provider=None,
        dispatch_ready=False,
        executable_pin_provider=None,
        service_measurer=None,
        process_measurer=None,
        capture_output=False,
    ):
        self.deployment = deployment
        self.host_key = host_key
        self.authority_catalogue = authority_catalogue
        self.grant_provider = grant_provider
        self.journal = journal
        self.host_catalogue = host_catalogue
        self.isolation_backend = isolation_backend or WindowsIsolationBackend()
        self.executor_token_provider = executor_token_provider
        self.canary_proof_provider = canary_proof_provider
        self.dispatch_ready = bool(dispatch_ready)
        self.executable_pin_provider = executable_pin_provider
        self._service_measurer = service_measurer or measure_service
        self._process_measurer = process_measurer or measure_current_process
        self.capture_output = bool(capture_output)
        self.service_instance = uuid.uuid4().hex
        self._lock = threading.RLock()
        self._active: dict[str, dict] = {}

    @property
    def supports_real_mode(self) -> bool:
        return bool(
            self.deployment is not None
            and isinstance(self.host_key, CngKeyProvider)
            and self.host_key.purpose == KeyPurpose.HOST
            and isinstance(self.authority_catalogue, TrustCatalogue)
            and isinstance(self.host_catalogue, TrustCatalogue)
            and self.journal is not None
            and self.dispatch_ready
            and callable(self.executor_token_provider)
            and callable(self.canary_proof_provider)
        )

    def _acquire_token(self):
        if not callable(self.executor_token_provider):
            return None, None
        provided = self.executor_token_provider()
        if hasattr(provided, '__enter__') and hasattr(provided, '__exit__'):
            handle = provided.__enter__()
            return handle, provided
        return provided, None

    def _release_token(self, cm) -> None:
        if cm is not None:
            cm.__exit__(None, None, None)

    def doctor(self, *, challenge_nonce=None, now=None):
        current_time = int(time.time()) if now is None else int(now)
        blockers = []
        observations = {}
        if self.deployment is None:
            blockers.append('PUBLIC_DEPLOYMENT_NOT_PINNED')
        try:
            current = dict(self._process_measurer())
            if isinstance(current.get('creation_ticks'), int):
                current['creation_ticks'] = str(current['creation_ticks'])
            observations['host'] = current
            if self.deployment and current['sid'] != self.deployment.host_sid:
                blockers.append('HOST_SID_MISMATCH')
        except (OSError, WindowsHostBlocked) as exc:
            blockers.append(getattr(exc, 'code', 'HOST_IDENTITY_UNMEASURED'))

        if not isinstance(self.host_key, CngKeyProvider):
            blockers.append('PRODUCTION_HOST_KEY_NOT_OPEN')
        elif self.host_key.purpose != KeyPurpose.HOST:
            blockers.append('HOST_KEY_PURPOSE_MISMATCH')
        else:
            try:
                non_exportable = bool(self.host_key.private_export_is_forbidden())
                identity = dict(self.host_key.public_identity(), non_exportable=non_exportable)
                observations['host_key'] = identity
                if not non_exportable:
                    blockers.append('HOST_KEY_EXPORTABLE')
            except Exception:
                blockers.append('HOST_KEY_UNAVAILABLE')

        if not isinstance(self.authority_catalogue, TrustCatalogue):
            blockers.append('AUTHORITY_TRUST_NOT_PINNED')
        if not isinstance(self.host_catalogue, TrustCatalogue):
            blockers.append('HOST_TRUST_NOT_PINNED')
        if not callable(self.grant_provider):
            blockers.append('AUTHORITY_CHANNEL_NOT_CONFIGURED')

        if self.journal is None:
            blockers.append('DURABLE_HOST_STATE_NOT_OPEN')
        else:
            try:
                observations['journal'] = self.journal.audit()
                if not observations['journal']['valid']:
                    blockers.append('HOST_JOURNAL_INTEGRITY_FAILED')
            except Exception:
                blockers.append('DURABLE_HOST_STATE_UNAVAILABLE')

        if self.deployment:
            try:
                service = dict(self._service_measurer(self.deployment.service_name))
                if isinstance(service.get('process'), dict) and isinstance(service['process'].get('creation_ticks'), int):
                    service['process'] = dict(service['process'], creation_ticks=str(service['process']['creation_ticks']))
                observations['service'] = service
                if not service.get('matches_current_process'):
                    blockers.append('HOST_NOT_RUNNING_AS_PINNED_SERVICE')
                if service.get('service_type') != 0x10:
                    blockers.append('HOST_SERVICE_MUST_OWN_PROCESS')
                if service.get('process', {}).get('sid') != self.deployment.host_sid:
                    blockers.append('HOST_SERVICE_TOKEN_SID_UNVERIFIED')
            except (OSError, WindowsHostBlocked, AttributeError):
                blockers.append('HOST_SERVICE_UNMEASURED')

        if not self.dispatch_ready:
            blockers.append('AUTHENTICATED_HOST_IPC_NOT_IMPLEMENTED')

        token_handle = None
        token_cm = None
        try:
            if callable(self.executor_token_provider):
                token_handle, token_cm = self._acquire_token()
            canary_proof = self.canary_proof_provider() if callable(self.canary_proof_provider) else None
            isolation = self.isolation_backend.preflight(
                profile_name=self.deployment.profile_name if self.deployment else None,
                token_handle=token_handle,
                canary_proof=canary_proof,
                host_catalogue=self.host_catalogue,
                deployment=self.deployment,
                now=current_time,
            )
            observations['isolation'] = isolation
            blockers.extend(isolation.get('blockers', []))
        except (OSError, WindowsHostBlocked) as exc:
            blockers.append(getattr(exc, 'code', 'WINDOWS_ISOLATION_UNAVAILABLE'))
        finally:
            self._release_token(token_cm)

        if challenge_nonce is not None and (
            type(challenge_nonce) is not str or not _NONCE_RE.fullmatch(challenge_nonce)
        ):
            blockers.append('READY_NONCE_INVALID')

        observations = _sanitize_observations(observations)
        unique_blockers = list(dict.fromkeys(blockers))
        if unique_blockers:
            return dict(
                schema='agenthub.production-host-doctor/1',
                status='BLOCKED',
                reason_code='PRODUCTION_DEPLOYMENT_BLOCKED',
                blockers=unique_blockers,
                test_only=False,
                supports_real_mode=False,
                key_provider_kind='windows-cng-p256',
                host_fact_verification='NOT_RUN',
                execution_mode='PRODUCTION_BLOCKED',
                isolation_claim='NOT_VERIFIED',
                observations=observations,
            )

        doc = dict(
            schema='agenthub.production-host-doctor/1',
            status='READY',
            reason_code='OK',
            blockers=[],
            test_only=False,
            supports_real_mode=True,
            key_provider_kind='windows-cng-p256',
            host_fact_verification='VERIFIED',
            execution_mode='PRODUCTION_ISOLATED',
            isolation_claim='VERIFIED_OS_ISOLATION',
            host_instance=self.deployment.host_instance,
            service_instance=self.service_instance,
            policy_sha256=self.deployment.policy_sha256,
            observations=observations,
        )
        if challenge_nonce is not None:
            doctor_digest = digest({k: v for k, v in doc.items() if k != 'ready_attestation'})
            attestation_payload = {
                'host_instance': self.deployment.host_instance,
                'service_instance': self.service_instance,
                'host_sid': self.deployment.host_sid,
                'executor_sid': self.deployment.executor_sid,
                'policy_sha256': self.deployment.policy_sha256,
                'doctor_digest': doctor_digest,
                'nonce': challenge_nonce,
            }
            doc['ready_attestation'] = self.host_key.sign_envelope(
                attestation_payload,
                operation='host-ready-attestation',
                issued_at=current_time,
                expires_at=current_time + 60,
            )
        return doc

    def prepare(self, request, *, now=None):
        current_time = int(time.time()) if now is None else int(now)
        request_sha256 = validate_request(request)
        if self.deployment is None or self.authority_catalogue is None or not callable(self.grant_provider):
            raise SecurityError('PRODUCTION_DEPLOYMENT_BLOCKED')
        envelope = self.grant_provider(request_sha256)
        grant = verify_grant(
            envelope,
            self.authority_catalogue,
            request,
            now=current_time,
            host_instance=self.deployment.host_instance,
            host_sid=self.deployment.host_sid,
            executor_sid=self.deployment.executor_sid,
            policy_sha256=self.deployment.policy_sha256,
        )
        doctor_report = self.doctor(now=current_time)
        if doctor_report.get('status') != 'READY':
            raise SecurityError('PRODUCTION_DEPLOYMENT_BLOCKED')

        if not callable(self.executable_pin_provider):
            raise SecurityError('EXECUTABLE_HASH_PIN_REQUIRED')
        expected_exe_sha = self.executable_pin_provider(request['argv'][0])
        if type(expected_exe_sha) is not str or not _SHA256_RE.fullmatch(expected_exe_sha):
            raise SecurityError('EXECUTABLE_HASH_PIN_REQUIRED')

        launch_id = 'prod-' + uuid.uuid4().hex
        self.journal.consume(
            grant['grant_id'], grant['nonce'], request_sha256, launch_id, self.service_instance
        )

        control = None
        token_cm = None
        try:
            token_handle, token_cm = self._acquire_token()
            control = self.isolation_backend.prepare_suspended(
                request['argv'],
                cwd=request['cwd'],
                env=request['env'],
                launch_id=launch_id,
                profile_name=self.deployment.profile_name,
                token_handle=token_handle,
                expected_executor_sid=self.deployment.executor_sid,
                expected_executable_sha256=expected_exe_sha,
                capture_output=self.capture_output,
            )
            obs = control.observation
            permit_payload = {
                'schema': 'agenthub.production-resume-permit/1',
                'launch_id': launch_id,
                'grant_id': grant['grant_id'],
                'request_sha256': request_sha256,
                'policy_sha256': self.deployment.policy_sha256,
                'observation': obs,
            }
            permit = self.host_key.sign_envelope(
                permit_payload,
                operation='resume-permit',
                issued_at=current_time,
                expires_at=current_time + 120,
            )
            self.journal.transition(launch_id, 'RUNNING', fact_sha256=digest(permit))
        except Exception:
            cleanup_ok = True
            if control is not None:
                try:
                    control.close()
                except Exception:
                    cleanup_ok = False
            try:
                self.journal.transition(launch_id, 'NOT_STARTED' if cleanup_ok else 'UNKNOWN')
            except Exception:
                pass
            raise
        finally:
            self._release_token(token_cm)

        with self._lock:
            self._active[launch_id] = {
                'launch_id': launch_id,
                'grant_id': grant['grant_id'],
                'request_sha256': request_sha256,
                'timeout_seconds': float(request['timeout_seconds']),
                'control': control,
                'permit': permit,
                'state': 'PREPARED',
                'started_monotonic': None,
                'launch_fact': None,
                'outcome_fact': None,
            }
        return {
            'launch_id': launch_id,
            'grant_id': grant['grant_id'],
            'request_sha256': request_sha256,
            'state': 'PREPARED',
            'resume_permit': permit,
            'observation': obs,
        }

    def start(self, prepared, *, now=None):
        current_time = int(time.time()) if now is None else int(now)
        if type(prepared) is not dict or type(prepared.get('launch_id')) is not str:
            raise SecurityError('PRODUCTION_DEPLOYMENT_BLOCKED')
        launch_id = prepared['launch_id']
        with self._lock:
            entry = self._active.get(launch_id)
            if entry is None or entry['state'] != 'PREPARED':
                raise SecurityError('PRODUCTION_DEPLOYMENT_BLOCKED')
            canary_proof = self.canary_proof_provider() if callable(self.canary_proof_provider) else None
            obs = entry['control'].resume(
                fact_envelope=entry['permit'],
                catalogue=self.host_catalogue,
                journal=self.journal,
                canary_proof=canary_proof,
                host_instance=self.deployment.host_instance,
                now=current_time,
            )
            fact_payload = {
                'schema': LAUNCH_FACT_SCHEMA,
                'launch_id': launch_id,
                'grant_id': entry['grant_id'],
                'request_sha256': entry['request_sha256'],
                'policy_sha256': self.deployment.policy_sha256,
                'host_instance': self.deployment.host_instance,
                'service_instance': self.service_instance,
                'resume_permit_sha256': digest(entry['permit']),
                'canary_qualification_sha256': digest(canary_proof),
                'observation': obs,
                'resumed_at': current_time,
            }
            launch_fact = self.host_key.sign_envelope(
                fact_payload,
                operation='launch-fact',
                issued_at=current_time,
                expires_at=current_time + 3600,
            )
            entry['state'] = 'RUNNING'
            entry['started_monotonic'] = time.monotonic()
            entry['launch_fact'] = launch_fact
            return {
                'launch_id': launch_id,
                'state': 'RUNNING',
                'launch_fact': launch_fact,
                'observation': obs,
            }

    def _finalize_entry(self, entry, terminal_state: str, *, exit_code, tree_empty: bool, now: int):
        if entry.get('outcome_fact') is not None:
            return entry['outcome_fact']
        output = {'stdout_bytes': 0, 'stderr_bytes': 0,
                  'stdout_sha256': hashlib.sha256(b'').hexdigest(),
                  'stderr_sha256': hashlib.sha256(b'').hexdigest()}
        if hasattr(entry['control'], 'collect_output'):
            output = entry['control'].collect_output()
        launch_fact = entry.get('launch_fact')
        launch_fact_sha = digest(launch_fact) if launch_fact is not None else None
        self.journal.transition(entry['launch_id'], terminal_state, fact_sha256=launch_fact_sha)
        outcome_payload = {
            'schema': OUTCOME_FACT_SCHEMA,
            'launch_id': entry['launch_id'],
            'grant_id': entry['grant_id'],
            'request_sha256': entry['request_sha256'],
            'policy_sha256': self.deployment.policy_sha256,
            'host_instance': self.deployment.host_instance,
            'service_instance': self.service_instance,
            'launch_fact_sha256': launch_fact_sha,
            'terminal_state': terminal_state,
            'exit_code': exit_code,
            'tree_empty': bool(tree_empty),
            'stdout_sha256': output['stdout_sha256'],
            'stderr_sha256': output['stderr_sha256'],
            'stdout_bytes': int(output['stdout_bytes']),
            'stderr_bytes': int(output['stderr_bytes']),
            'finished_at': now,
        }
        outcome_fact = self.host_key.sign_envelope(
            outcome_payload,
            operation='outcome-fact',
            issued_at=now,
            expires_at=now + 3600,
        )
        entry['state'] = terminal_state
        entry['outcome_fact'] = outcome_fact
        return outcome_fact

    def _lookup(self, handle):
        if self.journal is None or type(handle) is not dict or type(handle.get('launch_id')) is not str:
            return dict(state='UNKNOWN', reason_code='LAUNCH_UNKNOWN', retry_permitted=False)
        try:
            row = self.journal.get(handle['launch_id'])
        except StateError as exc:
            return dict(state='UNKNOWN', reason_code=exc.code, retry_permitted=False)
        return dict(
            state=row['state'],
            launch_id=row['launch_id'],
            reason_code='PROCESS_OBSERVATION_UNAVAILABLE',
            retry_permitted=False,
        )

    def poll(self, handle, *, now=None):
        current_time = int(time.time()) if now is None else int(now)
        if type(handle) is dict and type(handle.get('launch_id')) is str:
            with self._lock:
                entry = self._active.get(handle['launch_id'])
                if entry is not None:
                    if entry['outcome_fact'] is not None:
                        return {
                            'launch_id': entry['launch_id'],
                            'state': entry['state'],
                            'outcome_fact': entry['outcome_fact'],
                            'retry_permitted': False,
                        }
                    status = entry['control'].poll()
                    if (
                        entry['state'] == 'RUNNING'
                        and entry['started_monotonic'] is not None
                        and (time.monotonic() - entry['started_monotonic']) > entry['timeout_seconds']
                        and not status.get('process_exited')
                    ):
                        cancel_res = entry['control'].cancel('TIMEOUT')
                        outcome_fact = self._finalize_entry(
                            entry, 'TIMEOUT',
                            exit_code=cancel_res.get('exit_code'),
                            tree_empty=bool(cancel_res.get('tree_empty')),
                            now=current_time,
                        )
                        return {
                            'launch_id': entry['launch_id'],
                            'state': 'TIMEOUT',
                            'tree_empty': bool(cancel_res.get('tree_empty')),
                            'outcome_fact': outcome_fact,
                            'retry_permitted': False,
                        }
                    if entry['state'] == 'RUNNING' and status.get('process_exited') and status.get('tree_empty'):
                        exit_code = status.get('exit_code')
                        terminal = 'SUCCEEDED' if exit_code == 0 else 'FAILED'
                        outcome_fact = self._finalize_entry(
                            entry, terminal,
                            exit_code=exit_code,
                            tree_empty=True,
                            now=current_time,
                        )
                        return {
                            'launch_id': entry['launch_id'],
                            'state': terminal,
                            'exit_code': exit_code,
                            'tree_empty': True,
                            'outcome_fact': outcome_fact,
                            'retry_permitted': False,
                        }
                    return {
                        'launch_id': entry['launch_id'],
                        'state': entry['state'],
                        'process_exited': status.get('process_exited'),
                        'active_processes': status.get('active_processes'),
                        'tree_empty': status.get('tree_empty'),
                        'retry_permitted': False,
                    }
        return self._lookup(handle)

    def cancel(self, handle, *, now=None):
        current_time = int(time.time()) if now is None else int(now)
        if type(handle) is dict and type(handle.get('launch_id')) is str:
            with self._lock:
                entry = self._active.get(handle['launch_id'])
                if entry is not None:
                    if entry['outcome_fact'] is not None:
                        return {
                            'launch_id': entry['launch_id'],
                            'state': entry['state'],
                            'cancel_verified': entry['state'] == 'CANCELLED',
                            'outcome_fact': entry['outcome_fact'],
                            'retry_permitted': False,
                        }
                    cancel_res = entry['control'].cancel('CANCELLED')
                    outcome_fact = self._finalize_entry(
                        entry, 'CANCELLED',
                        exit_code=cancel_res.get('exit_code'),
                        tree_empty=bool(cancel_res.get('tree_empty')),
                        now=current_time,
                    )
                    return {
                        'launch_id': entry['launch_id'],
                        'state': 'CANCELLED',
                        'cancel_verified': True,
                        'tree_empty': bool(cancel_res.get('tree_empty')),
                        'outcome_fact': outcome_fact,
                        'retry_permitted': False,
                    }
        result = self._lookup(handle)
        result['cancel_verified'] = False
        return result

    def reconcile(self, handle):
        if self.journal:
            self.journal.recover(self.service_instance)
        if type(handle) is dict and type(handle.get('launch_id')) is str:
            with self._lock:
                entry = self._active.get(handle['launch_id'])
                if entry is not None:
                    res = self.poll(handle)
                    res['process_recovery'] = 'LIVE_OBSERVED'
                    return res
        result = self._lookup(handle)
        result['process_recovery'] = 'NOT_RUN'
        return result

    def cleanup(self, handle):
        if type(handle) is dict and type(handle.get('launch_id')) is str:
            with self._lock:
                entry = self._active.get(handle['launch_id'])
                if entry is not None:
                    entry['control'].close()
                    del self._active[handle['launch_id']]
                    return {
                        'launch_id': entry['launch_id'],
                        'state': entry['state'],
                        'evidence_retained': True,
                        'process_cleanup_verified': True,
                        'launch_fact': entry.get('launch_fact'),
                        'outcome_fact': entry.get('outcome_fact'),
                        'retry_permitted': False,
                    }
        result = self._lookup(handle)
        result['evidence_retained'] = True
        result['process_cleanup_verified'] = False
        return result
