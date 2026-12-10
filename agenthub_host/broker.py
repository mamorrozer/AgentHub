"""Lifecycle-shaped production preflight, intentionally closed until isolation exists.

This module is not a fallback execution path. In particular it cannot launch an
ordinary process and relabel its signature as proof of OS isolation.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re
import time
import uuid

from .keys import CngKeyProvider, KeyPurpose, TrustCatalogue
from .protocol import SecurityError, digest, validate_request, verify_grant
from .state import StateError
from .windows import WindowsHostBlocked, WindowsIsolationBackend, measure_current_process, measure_service


@dataclass(frozen=True)
class Deployment:
    host_instance: str
    host_sid: str
    executor_sid: str
    service_name: str
    profile_name: str

    def __post_init__(self):
        for field in ('host_instance','service_name','profile_name'):
            value = getattr(self,field)
            if type(value) is not str or not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}',value):
                raise ValueError('invalid public deployment identity: ' + field)
        for field in ('host_sid','executor_sid'):
            value = getattr(self,field)
            if type(value) is not str or not re.fullmatch(r'S-1-\d+(?:-\d+)+',value):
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
        # A future implementation must add image/ACL/capability/proxy policy
        # measurements with a schema bump. This digest is not boundary proof.
        return digest(dict(schema='agenthub.pending-windows-deployment/1',**asdict(self)))


class ProductionHostBroker:
    is_host_broker = True
    test_only = False
    supports_real_mode = False

    def __init__(self, *, deployment=None, host_key=None, authority_catalogue=None,
                 grant_provider=None, journal=None):
        self.deployment = deployment
        self.host_key = host_key
        self.authority_catalogue = authority_catalogue
        self.grant_provider = grant_provider
        self.journal = journal
        self.service_instance = uuid.uuid4().hex

    def doctor(self):
        blockers = []
        observations = {}
        if self.deployment is None:
            blockers.append('PUBLIC_DEPLOYMENT_NOT_PINNED')
        try:
            current = measure_current_process()
            observations['host'] = current
            if self.deployment and current['sid'] != self.deployment.host_sid:
                blockers.append('HOST_SID_MISMATCH')
        except (OSError,WindowsHostBlocked) as exc:
            blockers.append(getattr(exc,'code','HOST_IDENTITY_UNMEASURED'))
        if not isinstance(self.host_key,CngKeyProvider):
            blockers.append('PRODUCTION_HOST_KEY_NOT_OPEN')
        elif self.host_key.purpose != KeyPurpose.HOST:
            blockers.append('HOST_KEY_PURPOSE_MISMATCH')
        else:
            try:
                observations['host_key'] = self.host_key.public_identity()
                self.host_key.private_export_is_forbidden()
            except Exception:
                blockers.append('HOST_KEY_UNAVAILABLE')
        if not isinstance(self.authority_catalogue,TrustCatalogue):
            blockers.append('AUTHORITY_TRUST_NOT_PINNED')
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
                service = measure_service(self.deployment.service_name)
                observations['service'] = service
                if not service['matches_current_process']:
                    blockers.append('HOST_NOT_RUNNING_AS_PINNED_SERVICE')
                if service['service_type'] != 0x10:
                    blockers.append('HOST_SERVICE_MUST_OWN_PROCESS')
                if service.get('process',{}).get('sid') != self.deployment.host_sid:
                    blockers.append('HOST_SERVICE_TOKEN_SID_UNVERIFIED')
            except (OSError,WindowsHostBlocked,AttributeError):
                blockers.append('HOST_SERVICE_UNMEASURED')
        try:
            isolation = WindowsIsolationBackend().preflight(
                profile_name=self.deployment.profile_name if self.deployment else None)
            observations['isolation'] = isolation
            blockers.extend(isolation['blockers'])
        except (OSError,WindowsHostBlocked) as exc:
            blockers.append(getattr(exc,'code','WINDOWS_ISOLATION_UNAVAILABLE'))
        # This source intentionally contains no READY branch. Future deployment
        # needs an implemented independently tested launcher and trust transport.
        blockers.extend(['PRODUCTION_FACT_LAUNCH_PATH_NOT_IMPLEMENTED',
                         'AUTHENTICATED_HOST_IPC_NOT_IMPLEMENTED',
                         'SCM_SERVICE_DEPLOYMENT_NOT_VERIFIED',
                         'PREVIEW_PORT_REAL_MODE_DISABLED'])
        return dict(schema='agenthub.production-host-doctor/1',status='BLOCKED',
                    reason_code='PRODUCTION_DEPLOYMENT_BLOCKED',blockers=list(dict.fromkeys(blockers)),
                    test_only=False,supports_real_mode=False,
                    key_provider_kind='windows-cng-p256',
                    host_fact_verification='NOT_RUN',execution_mode='PRODUCTION_BLOCKED',
                    isolation_claim='NOT_VERIFIED',observations=observations)

    def prepare(self, request):
        request_sha256 = validate_request(request)
        if self.deployment is None or self.authority_catalogue is None or not callable(self.grant_provider):
            raise SecurityError('PRODUCTION_DEPLOYMENT_BLOCKED')
        # Validate externally issued authorization. Expectations in Deployment
        # are pins, not OS evidence; doctor separately measures actual tokens.
        envelope = self.grant_provider(request_sha256)
        verify_grant(envelope,self.authority_catalogue,request,now=int(time.time()),
                     host_instance=self.deployment.host_instance,
                     host_sid=self.deployment.host_sid,executor_sid=self.deployment.executor_sid,
                     policy_sha256=self.deployment.policy_sha256)
        self.doctor()
        raise SecurityError('PRODUCTION_DEPLOYMENT_BLOCKED')

    def start(self, prepared):
        raise SecurityError('PRODUCTION_DEPLOYMENT_BLOCKED')

    def _lookup(self, handle):
        if self.journal is None or type(handle) is not dict or type(handle.get('launch_id')) is not str:
            return dict(state='UNKNOWN',reason_code='LAUNCH_UNKNOWN',retry_permitted=False)
        try:
            row = self.journal.get(handle['launch_id'])
        except StateError as exc:
            return dict(state='UNKNOWN',reason_code=exc.code,retry_permitted=False)
        return dict(state=row['state'],launch_id=row['launch_id'],
                    reason_code='PROCESS_OBSERVATION_UNAVAILABLE',retry_permitted=False)

    def poll(self, handle):
        return self._lookup(handle)

    def cancel(self, handle):
        # Never terminate a supplied PID or claim cancellation without a native
        # Job handle and matching creation/token observations.
        result = self._lookup(handle)
        result['cancel_verified'] = False
        return result

    def reconcile(self, handle):
        if self.journal:
            self.journal.recover(self.service_instance)
        result = self._lookup(handle)
        result['process_recovery'] = 'NOT_RUN'
        return result

    def cleanup(self, handle):
        result = self._lookup(handle)
        result['evidence_retained'] = True
        result['process_cleanup_verified'] = False
        return result
