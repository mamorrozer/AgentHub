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

from .keys import CngKeyProvider, KeyPurpose, TrustCatalogue, verify_envelope
from .protocol import (
    LAUNCH_FACT_SCHEMA,
    MAX_GRANT_LIFETIME,
    OUTCOME_FACT_SCHEMA,
    SecurityError,
    digest,
    validate_request,
    verify_grant,
)
from .security_policy import CanaryQualificationGate, DeploymentSecurityPolicy, VerificationScope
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
        security_policy=None,
        expected_scope=None,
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
        self.security_policy = security_policy
        self.expected_scope = expected_scope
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
            and getattr(self.journal, "production_anchored", False) is True
            and self.dispatch_ready
            and callable(self.executor_token_provider)
            and callable(self.executable_pin_provider)
            and callable(self.canary_proof_provider)
            and isinstance(self.security_policy, DeploymentSecurityPolicy)
            and isinstance(self.expected_scope, VerificationScope)
            and self.security_policy.matches_deployment(self.deployment)
        )

    def _require_service_instance(self, service_instance):
        if type(service_instance) is not str or not service_instance:
            raise SecurityError("SERVICE_INSTANCE_REQUIRED")
        if service_instance != self.service_instance:
            raise SecurityError("SERVICE_INSTANCE_MISMATCH")

    def _mark_unknown(self, launch_id, expected_state):
        if self.journal is not None and expected_state in {
            "CONSUMED", "PREPARING", "PREPARED", "STARTING", "RUNNING", "CANCELLING"
        }:
            try:
                self.journal.transition(
                    launch_id, "UNKNOWN", expected_state=expected_state
                )
            except Exception:
                # Recovery will convert any remaining in-flight record to UNKNOWN.
                pass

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
        if not isinstance(self.security_policy, DeploymentSecurityPolicy):
            blockers.append('DEPLOYMENT_SECURITY_POLICY_REQUIRED')
        elif not self.security_policy.matches_deployment(self.deployment):
            blockers.append('DEPLOYMENT_SECURITY_POLICY_MISMATCH')
        if not isinstance(self.expected_scope, VerificationScope):
            blockers.append('CANARY_SCOPE_REQUIRED')
        elif isinstance(self.security_policy, DeploymentSecurityPolicy):
            scope_matches, scope_blockers = self.expected_scope.matches_policy(self.security_policy)
            if not scope_matches:
                blockers.extend(scope_blockers)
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
                fingerprint = identity.get('fingerprint')
                if (not isinstance(self.host_catalogue, TrustCatalogue)
                        or not self.host_catalogue.pins_fingerprint(
                            fingerprint, purpose=KeyPurpose.HOST, now=current_time)):
                    blockers.append('HOST_KEY_FINGERPRINT_NOT_PINNED_IN_CATALOGUE')
                if (isinstance(self.security_policy, DeploymentSecurityPolicy)
                        and fingerprint not in self.security_policy.pinned_host_key_fingerprints):
                    blockers.append('HOST_KEY_FINGERPRINT_NOT_PINNED_IN_POLICY')
            except Exception:
                blockers.append('HOST_KEY_UNAVAILABLE')

        if not isinstance(self.authority_catalogue, TrustCatalogue):
            blockers.append('AUTHORITY_TRUST_NOT_PINNED')
        if not isinstance(self.host_catalogue, TrustCatalogue):
            blockers.append('HOST_TRUST_NOT_PINNED')
        if not callable(self.grant_provider):
            blockers.append('AUTHORITY_CHANNEL_NOT_CONFIGURED')
        if not callable(self.executor_token_provider):
            blockers.append('EXECUTOR_TOKEN_PROVIDER_NOT_CONFIGURED')
        if not callable(self.executable_pin_provider):
            blockers.append('EXECUTABLE_PIN_PROVIDER_NOT_CONFIGURED')

        if self.journal is None:
            blockers.append('DURABLE_HOST_STATE_NOT_OPEN')
        else:
            try:
                observations['journal'] = self.journal.audit()
                if not observations['journal']['valid']:
                    blockers.append('HOST_JOURNAL_INTEGRITY_FAILED')
                if getattr(self.journal, 'production_anchored', False) is not True:
                    blockers.append('EXTERNAL_REPLAY_ANCHOR_UNAVAILABLE')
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
            if isinstance(self.security_policy, DeploymentSecurityPolicy):
                qualification = CanaryQualificationGate.evaluate(
                    canary_proof,
                    host_catalogue=self.host_catalogue,
                    security_policy=self.security_policy,
                    now=current_time,
                    expected_scope=self.expected_scope,
                    executor_token_handle=token_handle,
                )
            else:
                qualification = {
                    'status': 'BLOCKED', 'production_eligible': False,
                    'evidence_tier': None, 'reason_code': 'SECURITY_POLICY_REQUIRED',
                    'blockers': ['SECURITY_POLICY_REQUIRED'], 'qualification_id': None,
                    'security_policy_sha256': None,
                }
            observations['qualification'] = qualification
            observations['canary_proof_sha256'] = (
                digest(canary_proof) if type(canary_proof) is dict else None
            )
            if (qualification.get('production_eligible') is not True
                    or qualification.get('evidence_tier') != 'REAL_OS_VERIFIED'):
                blockers.extend(qualification.get('blockers', [])
                                or [qualification.get('reason_code') or 'CANARY_QUALIFICATION_REQUIRED'])
            isolation = self.isolation_backend.preflight(
                profile_name=self.deployment.profile_name if self.deployment else None,
                token_handle=token_handle,
                canary_proof=canary_proof,
                host_catalogue=self.host_catalogue,
                deployment=self.deployment,
                security_policy=self.security_policy,
                expected_scope=self.expected_scope,
                now=current_time,
            )
            observations['isolation'] = isolation
            blockers.extend(isolation.get('blockers', []))
            isolation_qualification = isolation.get('qualification') if type(isolation) is dict else None
            if (type(isolation_qualification) is not dict
                    or isolation_qualification.get('production_eligible') is not True
                    or isolation_qualification.get('evidence_tier') != 'REAL_OS_VERIFIED'
                    or isolation_qualification.get('qualification_id') != qualification.get('qualification_id')
                    or isolation_qualification.get('security_policy_sha256') != self.security_policy.security_policy_sha256):
                blockers.append('ISOLATION_BACKEND_QUALIFICATION_MISMATCH')
        except (OSError, WindowsHostBlocked) as exc:
            blockers.append(getattr(exc, 'code', 'WINDOWS_ISOLATION_UNAVAILABLE'))
        except Exception as exc:
            blockers.append(getattr(exc, 'code', 'WINDOWS_ISOLATION_PREFLIGHT_FAILED'))
        finally:
            try:
                self._release_token(token_cm)
            except Exception:
                blockers.append('EXECUTOR_TOKEN_RELEASE_FAILED')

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
            security_policy_sha256=self.security_policy.security_policy_sha256,
            qualification_id=observations['isolation']['qualification']['qualification_id'],
            scope_sha256=digest(self.expected_scope.to_dict()),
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
                'security_policy_sha256': self.security_policy.security_policy_sha256,
                'qualification_id': observations['isolation']['qualification']['qualification_id'],
                'scope_sha256': digest(self.expected_scope.to_dict()),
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

    def prepare(self, request, *, service_instance=None, now=None):
        self._require_service_instance(service_instance)
        current_time = int(time.time()) if now is None else int(now)
        request_sha256 = validate_request(request)
        if self.deployment is None or self.authority_catalogue is None or not callable(self.grant_provider):
            raise SecurityError('PRODUCTION_DEPLOYMENT_BLOCKED')
        envelope = self.grant_provider(request_sha256)
        # A2 validates the signed grant payload lifetime. Also cap the outer
        # signature envelope so an Authority cannot wrap a short grant in an
        # indefinitely reusable envelope. Verify with the key primitive before
        # the shared protocol validator checks grant bindings and payload TTL.
        verify_envelope(
            envelope, self.authority_catalogue,
            expected_purpose=KeyPurpose.AUTHORITY,
            expected_operation='launch-grant', now=current_time,
            max_lifetime=MAX_GRANT_LIFETIME,
        )
        grant = verify_grant(
            envelope, self.authority_catalogue, request, now=current_time,
            host_instance=self.deployment.host_instance, host_sid=self.deployment.host_sid,
            executor_sid=self.deployment.executor_sid, policy_sha256=self.deployment.policy_sha256,
        )
        if (not isinstance(self.security_policy, DeploymentSecurityPolicy)
                or not isinstance(self.expected_scope, VerificationScope)
                or not self.security_policy.matches_deployment(self.deployment)):
            raise SecurityError('PRODUCTION_DEPLOYMENT_BLOCKED')
        if not self.security_policy.resolve_workspace_root(request['cwd']):
            raise SecurityError('WORKSPACE_OUTSIDE_SECURITY_POLICY')
        doctor_report = self.doctor(now=current_time)
        if doctor_report.get('status') != 'READY':
            raise SecurityError('PRODUCTION_DEPLOYMENT_BLOCKED')
        qualification = doctor_report['observations'].get('qualification') or {}
        if (qualification.get('production_eligible') is not True
                or qualification.get('evidence_tier') != 'REAL_OS_VERIFIED'):
            raise SecurityError(qualification.get('reason_code') or 'CANARY_QUALIFICATION_REQUIRED')
        canary_proof = self.canary_proof_provider()
        proof_sha256 = digest(canary_proof)
        if proof_sha256 != doctor_report['observations'].get('canary_proof_sha256'):
            raise SecurityError('CANARY_PROOF_CHANGED_DURING_PREPARE')

        if not callable(self.executable_pin_provider):
            raise SecurityError('EXECUTABLE_HASH_PIN_REQUIRED')
        expected_exe_sha = self.executable_pin_provider(request['argv'][0])
        if (type(expected_exe_sha) is not str or not _SHA256_RE.fullmatch(expected_exe_sha)
                or expected_exe_sha not in self.security_policy.allowed_executable_sha256s):
            raise SecurityError('EXECUTABLE_HASH_PIN_REQUIRED')

        launch_id = 'prod-' + uuid.uuid4().hex
        self.journal.consume(grant['grant_id'], grant['nonce'], request_sha256,
                             launch_id, self.service_instance)
        self.journal.transition(launch_id, 'PREPARING', expected_state='CONSUMED')
        control = None
        token_cm = None
        try:
            token_handle, token_cm = self._acquire_token()
            control = self.isolation_backend.prepare_suspended(
                request['argv'], cwd=request['cwd'], env=request['env'], launch_id=launch_id,
                profile_name=self.deployment.profile_name, token_handle=token_handle,
                expected_executor_sid=self.deployment.executor_sid,
                expected_executable_sha256=expected_exe_sha,
                expected_appcontainer_sid=self.security_policy.appcontainer_sid,
                capture_output=self.capture_output,
            )
            obs = control.observation
            permit_payload = {
                'schema': 'agenthub.production-resume-permit/1',
                'launch_id': launch_id,
                'grant_id': grant['grant_id'],
                'request_sha256': request_sha256,
                'policy_sha256': self.deployment.policy_sha256,
                'security_policy_sha256': self.security_policy.security_policy_sha256,
                'scope_sha256': digest(self.expected_scope.to_dict()),
                'qualification_id': qualification['qualification_id'],
                'canary_proof_sha256': proof_sha256,
                'host_instance': self.deployment.host_instance,
                'observation': obs,
            }
            permit = self.host_key.sign_envelope(
                permit_payload, operation='resume-permit', issued_at=current_time,
                expires_at=current_time + 120,
            )
            self.journal.transition(
                launch_id, 'PREPARED', expected_state='PREPARING',
                fact_name='resume_permit', fact_envelope=permit,
            )
            # Releasing a token handle is part of prepare, not best-effort
            # bookkeeping: failure must tear down the suspended process before
            # any prepared permit can escape to a caller.
            release_cm, token_cm = token_cm, None
            self._release_token(release_cm)
        except Exception:
            release_cm, token_cm = token_cm, None
            if release_cm is not None:
                try:
                    self._release_token(release_cm)
                except Exception:
                    pass
            cleanup_ok = control is None
            if control is not None:
                try:
                    cleanup = control.cancel('PREPARE_FAILURE')
                    cleanup_ok = (cleanup.get('process_exited') is True
                                  and cleanup.get('tree_empty') is True)
                    control.close()
                except Exception:
                    cleanup_ok = False
            try:
                current_state = self.journal.get(launch_id)['state']
                if current_state in {'PREPARING', 'PREPARED'}:
                    self.journal.transition(
                        launch_id, 'NOT_STARTED' if cleanup_ok else 'UNKNOWN',
                        expected_state=current_state,
                    )
            except Exception:
                self._mark_unknown(launch_id, 'PREPARED')
                self._mark_unknown(launch_id, 'PREPARING')
            raise

        with self._lock:
            self._active[launch_id] = {
                'launch_id': launch_id, 'grant_id': grant['grant_id'],
                'request_sha256': request_sha256,
                'timeout_seconds': float(request['timeout_seconds']),
                'control': control, 'permit': permit, 'permit_sha256': digest(permit),
                'state': 'PREPARED', 'started_monotonic': None,
                'launch_fact': None, 'outcome_fact': None,
                'canary_proof_sha256': proof_sha256,
                'qualification_id': qualification['qualification_id'],
                'security_policy_sha256': self.security_policy.security_policy_sha256,
                'scope_sha256': digest(self.expected_scope.to_dict()),
            }
        return {
            'launch_id': launch_id, 'service_instance': self.service_instance,
            'grant_id': grant['grant_id'], 'request_sha256': request_sha256,
            'state': 'PREPARED', 'resume_permit': permit, 'observation': obs,
        }

    def _abort_prepared(self, entry, reason):
        launch_id = entry['launch_id']
        cleanup_ok = False
        try:
            result = entry['control'].cancel(reason)
            cleanup_ok = result.get('process_exited') is True and result.get('tree_empty') is True
            if cleanup_ok:
                entry['control'].close()
        except Exception:
            cleanup_ok = False
        try:
            self.journal.transition(
                launch_id, 'NOT_STARTED' if cleanup_ok else 'UNKNOWN',
                expected_state='PREPARED',
            )
        except Exception:
            self._mark_unknown(launch_id, 'PREPARED')
            cleanup_ok = False
        entry['state'] = 'NOT_STARTED' if cleanup_ok else 'UNKNOWN'
        return cleanup_ok

    def start(self, prepared, *, service_instance=None, now=None):
        self._require_service_instance(service_instance)
        current_time = int(time.time()) if now is None else int(now)
        if type(prepared) is not dict or type(prepared.get('launch_id')) is not str:
            raise SecurityError('PRODUCTION_DEPLOYMENT_BLOCKED')
        launch_id = prepared['launch_id']
        with self._lock:
            entry = self._active.get(launch_id)
            if entry is None or entry['state'] != 'PREPARED':
                raise SecurityError('PRODUCTION_DEPLOYMENT_BLOCKED')
            if (prepared.get('service_instance') != self.service_instance
                    or digest(prepared.get('resume_permit')) != entry['permit_sha256']):
                self._abort_prepared(entry, 'PREPARED_HANDLE_MISMATCH')
                raise SecurityError('PREPARED_HANDLE_MISMATCH')
            doctor_report = self.doctor(now=current_time)
            doctor_observations = doctor_report.get('observations') or {}
            qualification = doctor_observations.get('qualification') or {}
            canary_proof = self.canary_proof_provider() if callable(self.canary_proof_provider) else None
            if (doctor_report.get('status') != 'READY'
                    or digest(canary_proof) != entry['canary_proof_sha256']
                    or doctor_observations.get('canary_proof_sha256') != entry['canary_proof_sha256']
                    or qualification.get('qualification_id') != entry['qualification_id']
                    or qualification.get('production_eligible') is not True
                    or self.security_policy.security_policy_sha256 != entry['security_policy_sha256']
                    or digest(self.expected_scope.to_dict()) != entry['scope_sha256']):
                self._abort_prepared(entry, 'QUALIFICATION_BINDING_CHANGED')
                raise SecurityError('QUALIFICATION_BINDING_CHANGED')

            token_handle = None
            token_cm = None
            try:
                token_handle, token_cm = self._acquire_token()
                self.journal.transition(launch_id, 'STARTING', expected_state='PREPARED')
                entry['state'] = 'STARTING'
                obs = entry['control'].resume(
                    fact_envelope=entry['permit'], catalogue=self.host_catalogue,
                    journal=self.journal, canary_proof=canary_proof,
                    host_instance=self.deployment.host_instance, now=current_time,
                    security_policy=self.security_policy, expected_scope=self.expected_scope,
                    executor_token_handle=token_handle,
                    expected_qualification_id=entry['qualification_id'],
                )
                fact_payload = {
                    'schema': LAUNCH_FACT_SCHEMA,
                    'launch_id': launch_id, 'grant_id': entry['grant_id'],
                    'request_sha256': entry['request_sha256'],
                    'policy_sha256': self.deployment.policy_sha256,
                    'security_policy_sha256': self.security_policy.security_policy_sha256,
                    'qualification_id': entry['qualification_id'],
                    'scope_sha256': entry['scope_sha256'],
                    'host_instance': self.deployment.host_instance,
                    'service_instance': self.service_instance,
                    'resume_permit_sha256': entry['permit_sha256'],
                    'canary_qualification_sha256': entry['canary_proof_sha256'],
                    'observation': obs, 'resumed_at': current_time,
                }
                launch_fact = self.host_key.sign_envelope(
                    fact_payload, operation='launch-fact', issued_at=current_time,
                    expires_at=current_time + 3600,
                )
                self.journal.transition(
                    launch_id, 'RUNNING', expected_state='STARTING',
                    fact_name='launch_fact', fact_envelope=launch_fact,
                )
                entry['state'] = 'RUNNING'
                entry['started_monotonic'] = time.monotonic()
                entry['launch_fact'] = launch_fact
                release_cm, token_cm = token_cm, None
                self._release_token(release_cm)
            except Exception:
                if entry['state'] in {'STARTING', 'RUNNING'}:
                    try:
                        result = entry['control'].cancel('START_FAILURE')
                        if result.get('process_exited') is not True or result.get('tree_empty') is not True:
                            raise WindowsHostBlocked('JOB_CLEANUP_NOT_CONFIRMED')
                    except Exception:
                        pass
                    self._mark_unknown(launch_id, entry['state'])
                    entry['state'] = 'UNKNOWN'
                release_cm, token_cm = token_cm, None
                if release_cm is not None:
                    try:
                        self._release_token(release_cm)
                    except Exception:
                        pass
                raise
            return {'launch_id': launch_id, 'service_instance': self.service_instance,
                    'state': 'RUNNING', 'launch_fact': entry['launch_fact'], 'observation': obs}

    def _finalize_entry(self, entry, terminal_state: str, *, exit_code,
                        tree_empty: bool, now: int):
        if entry.get('outcome_fact') is not None:
            return entry['outcome_fact']
        if tree_empty is not True or entry['state'] not in {'RUNNING', 'CANCELLING'}:
            self._mark_unknown(entry['launch_id'], entry['state'])
            entry['state'] = 'UNKNOWN'
            raise StateError('PROCESS_TREE_TERMINATION_UNVERIFIED')
        try:
            output = {'stdout_bytes': 0, 'stderr_bytes': 0,
                      'stdout_sha256': hashlib.sha256(b'').hexdigest(),
                      'stderr_sha256': hashlib.sha256(b'').hexdigest()}
            if hasattr(entry['control'], 'collect_output'):
                output = entry['control'].collect_output()
            launch_fact = entry.get('launch_fact')
            launch_fact_sha = digest(launch_fact) if launch_fact is not None else None
            outcome_payload = {
                'schema': OUTCOME_FACT_SCHEMA, 'launch_id': entry['launch_id'],
                'grant_id': entry['grant_id'], 'request_sha256': entry['request_sha256'],
                'policy_sha256': self.deployment.policy_sha256,
                'security_policy_sha256': entry['security_policy_sha256'],
                'qualification_id': entry['qualification_id'],
                'scope_sha256': entry['scope_sha256'],
                'host_instance': self.deployment.host_instance,
                'service_instance': self.service_instance,
                'launch_fact_sha256': launch_fact_sha,
                'terminal_state': terminal_state, 'exit_code': exit_code,
                'tree_empty': True, 'stdout_sha256': output['stdout_sha256'],
                'stderr_sha256': output['stderr_sha256'],
                'stdout_bytes': int(output['stdout_bytes']),
                'stderr_bytes': int(output['stderr_bytes']), 'finished_at': now,
            }
            outcome_fact = self.host_key.sign_envelope(
                outcome_payload, operation='outcome-fact', issued_at=now,
                expires_at=now + 3600,
            )
            self.journal.transition(
                entry['launch_id'], terminal_state, expected_state=entry['state'],
                fact_name='outcome_fact', fact_envelope=outcome_fact,
            )
        except Exception:
            self._mark_unknown(entry['launch_id'], entry['state'])
            entry['state'] = 'UNKNOWN'
            raise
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
        return dict(state=row['state'], launch_id=row['launch_id'],
                    reason_code='PROCESS_OBSERVATION_UNAVAILABLE', retry_permitted=False)

    def _cancel_entry(self, entry, terminal_state, current_time):
        if entry['state'] == 'PREPARED':
            verified = self._abort_prepared(entry, 'CANCELLED_BEFORE_START')
            return {'launch_id': entry['launch_id'],
                    'state': 'NOT_STARTED' if verified else 'UNKNOWN',
                    'cancel_verified': verified, 'tree_empty': verified,
                    'retry_permitted': False}

        transition_error = None
        if entry['state'] == 'RUNNING':
            try:
                self.journal.transition(
                    entry['launch_id'], 'CANCELLING', expected_state='RUNNING'
                )
            except Exception as exc:
                # Durable state failure must not prevent killing an already-running
                # process tree. Keep the journal's last known state for UNKNOWN
                # reconciliation, but proceed with the OS-level cancellation.
                transition_error = exc
            else:
                entry['state'] = 'CANCELLING'

        if entry['state'] not in {'RUNNING', 'CANCELLING'}:
            return {'launch_id': entry['launch_id'], 'state': entry['state'],
                    'cancel_verified': False, 'retry_permitted': False}
        try:
            result = entry['control'].cancel(terminal_state)
            if result.get('process_exited') is not True or result.get('tree_empty') is not True:
                raise WindowsHostBlocked('JOB_CLEANUP_NOT_CONFIRMED')

            if transition_error is not None:
                # The process tree is gone, but no terminal outcome can be
                # committed from RUNNING without first persisting CANCELLING.
                # Record UNKNOWN if possible; recovery also treats in-flight
                # RUNNING records as UNKNOWN after a host restart.
                self._mark_unknown(entry['launch_id'], 'RUNNING')
                entry['state'] = 'UNKNOWN'
                return {
                    'launch_id': entry['launch_id'], 'state': 'UNKNOWN',
                    'cancel_verified': True, 'tree_empty': True,
                    'reason_code': 'CANCELLING_STATE_PERSISTENCE_FAILED',
                    'persistence_error_code': getattr(
                        transition_error, 'code', type(transition_error).__name__
                    ),
                    'retry_permitted': False,
                }

            fact = self._finalize_entry(
                entry, terminal_state, exit_code=result.get('exit_code'),
                tree_empty=True, now=current_time,
            )
            return {'launch_id': entry['launch_id'], 'state': terminal_state,
                    'cancel_verified': True, 'tree_empty': True,
                    'outcome_fact': fact, 'retry_permitted': False}
        except Exception as exc:
            expected_state = entry['state']
            self._mark_unknown(entry['launch_id'], expected_state)
            entry['state'] = 'UNKNOWN'
            return {'launch_id': entry['launch_id'], 'state': 'UNKNOWN',
                    'cancel_verified': False, 'tree_empty': False,
                    'reason_code': getattr(exc, 'code', type(exc).__name__),
                    'retry_permitted': False}
    def poll(self, handle, *, service_instance=None, now=None):
        self._require_service_instance(service_instance)
        current_time = int(time.time()) if now is None else int(now)
        if type(handle) is dict and type(handle.get('launch_id')) is str:
            with self._lock:
                entry = self._active.get(handle['launch_id'])
                if entry is not None:
                    if entry['outcome_fact'] is not None:
                        return {'launch_id': entry['launch_id'], 'state': entry['state'],
                                'outcome_fact': entry['outcome_fact'], 'retry_permitted': False}
                    if entry['state'] == 'UNKNOWN':
                        return {'launch_id': entry['launch_id'], 'state': 'UNKNOWN',
                                'retry_permitted': False}
                    try:
                        status = entry['control'].poll()
                    except Exception as exc:
                        self._mark_unknown(entry['launch_id'], entry['state'])
                        entry['state'] = 'UNKNOWN'
                        return {'launch_id': entry['launch_id'], 'state': 'UNKNOWN',
                                'reason_code': getattr(exc, 'code', type(exc).__name__),
                                'retry_permitted': False}
                    if (entry['state'] == 'RUNNING' and entry['started_monotonic'] is not None
                            and (time.monotonic() - entry['started_monotonic']) >= entry['timeout_seconds']):
                        return self._cancel_entry(entry, 'TIMEOUT', current_time)
                    if (entry['state'] == 'RUNNING' and status.get('process_exited') is True
                            and status.get('tree_empty') is True):
                        exit_code = status.get('exit_code')
                        terminal = 'SUCCEEDED' if exit_code == 0 else 'FAILED'
                        try:
                            fact = self._finalize_entry(entry, terminal, exit_code=exit_code,
                                                        tree_empty=True, now=current_time)
                        except Exception as exc:
                            return {'launch_id': entry['launch_id'], 'state': 'UNKNOWN',
                                    'reason_code': getattr(exc, 'code', type(exc).__name__),
                                    'retry_permitted': False}
                        return {'launch_id': entry['launch_id'], 'state': terminal,
                                'exit_code': exit_code, 'tree_empty': True,
                                'outcome_fact': fact, 'retry_permitted': False}
                    return {'launch_id': entry['launch_id'], 'state': entry['state'],
                            'process_exited': status.get('process_exited'),
                            'active_processes': status.get('active_processes'),
                            'tree_empty': status.get('tree_empty'), 'retry_permitted': False}
        return self._lookup(handle)

    def cancel(self, handle, *, service_instance=None, now=None):
        self._require_service_instance(service_instance)
        current_time = int(time.time()) if now is None else int(now)
        if type(handle) is dict and type(handle.get('launch_id')) is str:
            with self._lock:
                entry = self._active.get(handle['launch_id'])
                if entry is not None:
                    if entry.get('outcome_fact') is not None:
                        return {'launch_id': entry['launch_id'], 'state': entry['state'],
                                'cancel_verified': entry['state'] == 'CANCELLED',
                                'outcome_fact': entry['outcome_fact'], 'retry_permitted': False}
                    return self._cancel_entry(entry, 'CANCELLED', current_time)
        result = self._lookup(handle)
        result['cancel_verified'] = False
        return result

    def reconcile(self, handle, *, service_instance=None):
        self._require_service_instance(service_instance)
        if self.journal:
            self.journal.recover(self.service_instance)
        if type(handle) is dict and type(handle.get('launch_id')) is str:
            with self._lock:
                entry = self._active.get(handle['launch_id'])
                if entry is not None:
                    result = self.poll(handle, service_instance=self.service_instance)
                    result['process_recovery'] = 'LIVE_OBSERVED'
                    return result
        result = self._lookup(handle)
        result['process_recovery'] = 'NOT_RUN'
        return result

    def cleanup(self, handle, *, service_instance=None, now=None):
        self._require_service_instance(service_instance)
        if type(handle) is dict and type(handle.get('launch_id')) is str:
            with self._lock:
                entry = self._active.get(handle['launch_id'])
                if entry is not None:
                    if entry['state'] in {'PREPARED', 'RUNNING', 'CANCELLING'}:
                        current_time = int(time.time()) if now is None else int(now)
                        cancelled = self._cancel_entry(entry, 'CANCELLED', current_time)
                        if cancelled.get('tree_empty') is not True:
                            return dict(cancelled, evidence_retained=True,
                                        process_cleanup_verified=False)
                    try:
                        entry['control'].close()
                        status = entry['control'].poll()
                        if status.get('process_exited') is not True or status.get('tree_empty') is not True:
                            raise WindowsHostBlocked('PROCESS_CLEANUP_NOT_VERIFIED')
                    except Exception as exc:
                        return {'launch_id': entry['launch_id'], 'state': 'UNKNOWN',
                                'reason_code': getattr(exc, 'code', type(exc).__name__),
                                'evidence_retained': True,
                                'process_cleanup_verified': False, 'retry_permitted': False}
                    del self._active[handle['launch_id']]
                    return {'launch_id': entry['launch_id'], 'state': entry['state'],
                            'evidence_retained': True, 'process_cleanup_verified': True,
                            'launch_fact': entry.get('launch_fact'),
                            'outcome_fact': entry.get('outcome_fact'), 'retry_permitted': False}
        result = self._lookup(handle)
        result['evidence_retained'] = True
        result['process_cleanup_verified'] = False
        return result
