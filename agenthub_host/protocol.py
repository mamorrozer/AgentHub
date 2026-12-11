"""Strict production Grant binding, separate from frozen TEST_ONLY protocols."""
from __future__ import annotations

import hashlib
import json
import math
import ntpath
import re


class SecurityError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def canonical(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(',', ':'),
                          ensure_ascii=False, allow_nan=False).encode('utf-8')
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise SecurityError('INVALID_CANONICAL_VALUE') from None


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def _require(condition, code):
    if not condition:
        raise SecurityError(code)


def _sha(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


REQUEST_FIELDS = frozenset((
    'schema', 'adapter_id', 'client_id', 'task_id', 'leader_task_id', 'plan_id',
    'step_id', 'run_id', 'attempt_id', 'session_id', 'argv', 'cwd', 'env',
    'timeout_seconds', 'prompt_sha256', 'input_manifest_sha256', 'budget',
    'execution_tier', 'execution_mode', 'production_eligible',
    'test_only', 'require_host_fact', 'real_mode', 'request_sha256',
))
GRANT_FIELDS = frozenset(('schema', 'grant_id', 'nonce', 'host_instance',
    'host_sid', 'executor_sid', 'request_sha256', 'issued_at', 'expires_at',
    'policy_sha256'))
MAX_GRANT_LIFETIME = 300


def validate_request(request):
    _require(type(request) is dict and set(request) == REQUEST_FIELDS,
             'REQUEST_SCHEMA_INVALID')
    _require(request['schema'] == 'agenthub.launch-request/1', 'REQUEST_SCHEMA_INVALID')
    _require(request['real_mode'] is True and request['test_only'] is False
             and request['require_host_fact'] is True, 'PRODUCTION_MODE_REQUIRED')
    # These are caller-requested mode selectors, not READY evidence. Actual
    # admission still requires the independently pinned deployment and Host
    # Attestation in ProductionHostBroker.
    _require(request['execution_tier'] == 'REAL_LOW_PRIVILEGE'
             and request['execution_mode'] == 'REAL_LOW_PRIVILEGE'
             and request['production_eligible'] is True,
             'PRODUCTION_MODE_REQUIRED')
    for field in ('adapter_id','client_id','task_id','leader_task_id','plan_id',
                  'step_id','run_id','attempt_id'):
        _require(type(request[field]) is str and 0 < len(request[field]) <= 256
                 and '\x00' not in request[field], 'REQUEST_ID_INVALID')
    _require(request['session_id'] is None or
             type(request['session_id']) is str and len(request['session_id']) <= 256,
             'REQUEST_SESSION_INVALID')
    argv = request['argv']
    _require(type(argv) is list and 0 < len(argv) <= 256
             and all(type(v) is str and '\x00' not in v for v in argv),
             'REQUEST_ARGV_INVALID')
    _require(ntpath.isabs(argv[0]) and bool(ntpath.splitdrive(argv[0])[0]),
             'EXECUTABLE_ABSOLUTE_PATH_REQUIRED')
    _require(type(request['cwd']) is str and '\x00' not in request['cwd']
             and ntpath.isabs(request['cwd']) and bool(ntpath.splitdrive(request['cwd'])[0]),
             'WORK_DIRECTORY_ABSOLUTE_PATH_REQUIRED')
    # Credentials belong in the separately deployed credential broker. Minimal
    # allowlist also excludes loader/Python startup injection and case aliases.
    env = request['env']
    _require(type(env) is dict and set(env) <= {'SystemRoot','TEMP','TMP','LANG',
             'PYTHONIOENCODING'} and all(type(v) is str and '\x00' not in v
                                       for v in env.values()), 'ENVIRONMENT_NOT_ALLOWED')
    timeout = request['timeout_seconds']
    _require(type(timeout) in (int,float) and 1 <= timeout <= 3600
             and math.isfinite(timeout), 'REQUEST_TIMEOUT_INVALID')
    _require(_sha(request['prompt_sha256']) and _sha(request['input_manifest_sha256']),
             'INPUT_DIGEST_INVALID')
    _require(type(request['budget']) is dict, 'BUDGET_INVALID')
    encoded = canonical(request)
    _require(len(encoded) <= 131072, 'REQUEST_TOO_LARGE')
    actual = digest({k:v for k,v in request.items() if k != 'request_sha256'})
    _require(_sha(request['request_sha256']) and actual == request['request_sha256'],
             'REQUEST_DIGEST_MISMATCH')
    return actual


def validate_grant_payload(grant, request, *, host_instance, host_sid,
                           executor_sid, policy_sha256, now):
    request_digest = validate_request(request)
    _require(type(grant) is dict and set(grant) == GRANT_FIELDS,
             'GRANT_SCHEMA_INVALID')
    _require(grant['schema'] == 'agenthub.production-grant/1', 'GRANT_SCHEMA_INVALID')
    _require(host_sid != executor_sid and host_sid and executor_sid,
             'NO_MEASURED_PRINCIPAL_SEPARATION')
    for key, expected in (('host_instance',host_instance), ('host_sid',host_sid),
                          ('executor_sid',executor_sid), ('policy_sha256',policy_sha256),
                          ('request_sha256',request_digest)):
        _require(grant[key] == expected, key.upper() + '_MISMATCH')
    _require(_sha(policy_sha256), 'POLICY_DIGEST_INVALID')
    for field in ('grant_id','nonce'):
        _require(type(grant[field]) is str and 0 < len(grant[field]) <= 256
                 and '\x00' not in grant[field], 'GRANT_ID_INVALID')
    issued, expires = grant['issued_at'], grant['expires_at']
    _require(type(issued) is int and type(expires) is int and
             issued <= now < expires and 0 < expires-issued <= MAX_GRANT_LIFETIME,
             'GRANT_EXPIRED_OR_INVALID_TIME')
    return grant


def verify_grant(envelope, catalogue, request, *, now, **binding):
    from .keys import KeyPurpose, verify_envelope
    payload = verify_envelope(envelope, catalogue, expected_purpose=KeyPurpose.AUTHORITY,
                              expected_operation='launch-grant', now=now)
    validate_grant_payload(payload, request, now=now, **binding)
    _require(payload['issued_at'] >= envelope['issued_at'] and
             payload['expires_at'] <= envelope['expires_at'], 'GRANT_ENVELOPE_TIME_MISMATCH')
    return payload


LEGACY_CANARY_QUALIFICATION_SCHEMA = 'agenthub.production-canary-qualification/1'
CANARY_QUALIFICATION_SCHEMA = 'agenthub.production-canary-qualification/2'
SYNTHETIC_CANARY_QUALIFICATION_SCHEMA = 'agenthub.synthetic-canary-qualification/2'
CANARY_QUALIFICATION_OPERATION = 'canary-qualification'
SYNTHETIC_CANARY_QUALIFICATION_OPERATION = 'canary-qualification-synthetic'
MAX_CANARY_LIFETIME = 86400
CANARY_QUALIFICATION_FIELDS = frozenset((
    'schema', 'qualification_id', 'evidence_tier', 'test_only',
    'host_instance', 'host_sid', 'executor_sid', 'appcontainer_sid',
    'profile_name', 'policy_sha256', 'security_policy_sha256',
    'policy_binding', 'verification_scope', 'execution_provenance',
    'file_canary', 'network_canary', 'file_canary_passed',
    'network_canary_passed', 'observation', 'issued_at', 'expires_at',
))

LAUNCH_FACT_SCHEMA = 'agenthub.production-launch-fact/1'
LAUNCH_FACT_FIELDS = frozenset((
    'schema', 'launch_id', 'grant_id', 'request_sha256', 'policy_sha256',
    'host_instance', 'service_instance', 'resume_permit_sha256',
    'canary_qualification_sha256', 'observation', 'resumed_at',
))

OUTCOME_FACT_SCHEMA = 'agenthub.production-outcome-fact/1'
TERMINAL_OUTCOME_STATES = frozenset((
    'SUCCEEDED', 'FAILED', 'CANCELLED', 'TIMEOUT', 'UNKNOWN', 'NOT_STARTED',
))
OUTCOME_FACT_FIELDS = frozenset((
    'schema', 'launch_id', 'grant_id', 'request_sha256', 'policy_sha256',
    'host_instance', 'service_instance', 'launch_fact_sha256', 'terminal_state',
    'exit_code', 'tree_empty', 'stdout_sha256', 'stderr_sha256',
    'stdout_bytes', 'stderr_bytes', 'finished_at',
))


def _ts(value):
    return type(value) is int and 0 <= value <= 2**53 - 1


def _nonempty_str(value, max_len=256):
    return type(value) is str and 0 < len(value) <= max_len and '\x00' not in value


def _sid(value):
    return type(value) is str and re.fullmatch(r'S-1-\d+(?:-\d+)+', value) is not None


def _appcontainer_sid(value):
    return type(value) is str and re.fullmatch(r'S-1-15-2(?:-\d+)+', value) is not None


def _validate_policy_binding(
    policy_binding,
    *,
    deployment_policy_sha256,
    security_policy_sha256,
    security_policy=None,
):
    from .security_policy import (
        ISOLATION_MODE_APPCONTAINER_ZERO_CAP,
        MAX_APPCONTAINER_INTEGRITY_RID,
        MIN_CANARY_TTL_SECONDS,
        NETWORK_EGRESS_DENY_ALL,
        SECURITY_POLICY_SCHEMA,
    )
    expected_fields = frozenset((
        'schema', 'policy_version', 'deployment_policy_sha256',
        'security_policy_sha256', 'isolation_mode', 'allowed_capabilities',
        'max_integrity_rid', 'require_non_elevated', 'require_job_kill_on_close',
        'network_egress_policy', 'require_loopback_denied',
        'require_external_denied', 'require_udp_denied', 'max_canary_ttl_seconds',
    ))
    _require(type(policy_binding) is dict and set(policy_binding) == expected_fields,
             'CANARY_POLICY_BINDING_INVALID')
    _require(policy_binding['schema'] == SECURITY_POLICY_SCHEMA,
             'CANARY_POLICY_BINDING_INVALID')
    _require(type(policy_binding['policy_version']) is int and policy_binding['policy_version'] >= 1,
             'CANARY_POLICY_BINDING_INVALID')
    _require(policy_binding['deployment_policy_sha256'] == deployment_policy_sha256,
             'CANARY_POLICY_MISMATCH')
    _require(policy_binding['security_policy_sha256'] == security_policy_sha256,
             'CANARY_POLICY_MISMATCH')
    _require(policy_binding['isolation_mode'] == ISOLATION_MODE_APPCONTAINER_ZERO_CAP,
             'CANARY_POLICY_BINDING_INVALID')
    _require(policy_binding['allowed_capabilities'] == [],
             'CANARY_POLICY_BINDING_INVALID')
    _require(
        type(policy_binding['max_integrity_rid']) is int
        and 0 <= policy_binding['max_integrity_rid'] <= MAX_APPCONTAINER_INTEGRITY_RID,
        'CANARY_POLICY_BINDING_INVALID',
    )
    _require(policy_binding['require_non_elevated'] is True
             and policy_binding['require_job_kill_on_close'] is True,
             'CANARY_POLICY_BINDING_INVALID')
    _require(policy_binding['network_egress_policy'] == NETWORK_EGRESS_DENY_ALL
             and policy_binding['require_loopback_denied'] is True
             and policy_binding['require_external_denied'] is True
             and policy_binding['require_udp_denied'] is True,
             'CANARY_POLICY_BINDING_INVALID')
    max_ttl = policy_binding['max_canary_ttl_seconds']
    _require(type(max_ttl) is int and MIN_CANARY_TTL_SECONDS <= max_ttl <= MAX_CANARY_LIFETIME,
             'CANARY_POLICY_BINDING_INVALID')
    if security_policy is not None:
        _require(policy_binding == security_policy.policy_binding(), 'CANARY_POLICY_MISMATCH')
    return policy_binding


def _validate_verification_scope(
    scope_dict,
    *,
    expected_scope,
    require_expected_scope: bool = True,
    security_policy=None,
):
    from .security_policy import VerificationScope
    if require_expected_scope and expected_scope is None:
        raise SecurityError('CANARY_SCOPE_REQUIRED')
    try:
        scope = VerificationScope.from_dict(scope_dict)
    except (ValueError, TypeError, KeyError):
        raise SecurityError('CANARY_SCOPE_INVALID') from None
    if expected_scope is not None:
        if isinstance(expected_scope, VerificationScope):
            expected_obj = expected_scope
        else:
            try:
                expected_obj = VerificationScope.from_dict(expected_scope)
            except (ValueError, TypeError, KeyError):
                raise SecurityError('CANARY_SCOPE_INVALID') from None
        ok_cmp, _ = scope.compare(expected_obj)
        _require(ok_cmp, 'CANARY_SCOPE_MISMATCH')
    if security_policy is not None:
        ok, _ = scope.matches_policy(security_policy)
        _require(ok, 'CANARY_SCOPE_MISMATCH')
    return scope


def _validate_execution_provenance(provenance, *, expected_qualifier_mode, observation):
    from .security_policy import (
        EXECUTION_PROVENANCE_SCHEMA,
        QUALIFIER_MODE_LIVE_WINDOWS,
        QUALIFIER_MODE_SYNTHETIC,
    )
    expected_fields = frozenset((
        'schema', 'qualifier_mode', 'backend_id',
        'host_measurement_source', 'executor_token_measurement_source',
        'child_measurement_source', 'host_pid', 'host_creation_ticks',
        'child_pid', 'child_creation_ticks',
        'loopback_listener_verified', 'host_disk_verified',
    ))
    _require(type(provenance) is dict and set(provenance) == expected_fields,
             'CANARY_PROVENANCE_INVALID')
    _require(provenance['schema'] == EXECUTION_PROVENANCE_SCHEMA,
             'CANARY_PROVENANCE_INVALID')
    mode = provenance['qualifier_mode']
    if expected_qualifier_mode == QUALIFIER_MODE_LIVE_WINDOWS:
        if mode == QUALIFIER_MODE_SYNTHETIC:
            raise SecurityError('CANARY_SYNTHETIC_NOT_PRODUCTION')
        _require(mode == QUALIFIER_MODE_LIVE_WINDOWS, 'CANARY_PROVENANCE_INVALID')
        _require(
            provenance['backend_id'] == 'windows-appcontainer'
            and provenance['host_measurement_source'] == 'WINDOWS_PROCESS_TOKEN'
            and provenance['executor_token_measurement_source'] == 'WINDOWS_TOKEN_HANDLE'
            and provenance['child_measurement_source'] == 'WINDOWS_PROCESS_TOKEN',
            'CANARY_PROVENANCE_INVALID',
        )
        host_pid = provenance['host_pid']
        child_pid = provenance['child_pid']
        _require(
            type(host_pid) is int and 0 < host_pid <= 0xFFFFFFFF
            and type(child_pid) is int and 0 < child_pid <= 0xFFFFFFFF
            and host_pid != child_pid
            and child_pid == observation.get('pid'),
            'CANARY_PROVENANCE_INVALID',
        )
        host_ticks = provenance['host_creation_ticks']
        child_ticks = provenance['child_creation_ticks']
        _require(
            type(host_ticks) is str and host_ticks.isdigit() and int(host_ticks) > 0
            and type(child_ticks) is str and child_ticks.isdigit() and int(child_ticks) > 0
            and host_ticks != child_ticks
            and child_ticks == str(observation.get('creation_ticks')),
            'CANARY_PROVENANCE_INVALID',
        )
        _require(
            provenance['loopback_listener_verified'] is True
            and provenance['host_disk_verified'] is True,
            'CANARY_PROVENANCE_INVALID',
        )
    else:
        _require(mode == expected_qualifier_mode, 'CANARY_PROVENANCE_INVALID')
        _require(
            _nonempty_str(provenance['backend_id'], 64)
            and _nonempty_str(provenance['host_measurement_source'], 64)
            and _nonempty_str(provenance['executor_token_measurement_source'], 64)
            and _nonempty_str(provenance['child_measurement_source'], 64)
            and type(provenance['host_pid']) is int and provenance['host_pid'] > 0
            and type(provenance['child_pid']) is int and provenance['child_pid'] > 0
            and type(provenance['host_creation_ticks']) is str and bool(provenance['host_creation_ticks'])
            and type(provenance['child_creation_ticks']) is str and bool(provenance['child_creation_ticks'])
            and type(provenance['loopback_listener_verified']) is bool
            and type(provenance['host_disk_verified']) is bool,
            'CANARY_PROVENANCE_INVALID',
        )
    return provenance


def _validate_file_canary_evidence(file_canary):
    from .security_policy import FILE_OS_POLICY_DENIED_WINERRORS, ProbeVerdict
    _require(type(file_canary) is dict, 'CANARY_SCHEMA_INVALID')
    _require(file_canary.get('verdict') == ProbeVerdict.VERIFIED.value, 'CANARY_NOT_PASSED')
    _require(
        file_canary.get('passed') is True
        and file_canary.get('negative_blocked') is True
        and file_canary.get('positive_allowed') is True
        and file_canary.get('escape_detected') is False,
        'CANARY_NOT_PASSED',
    )
    _require(
        file_canary.get('negative_read_blocked') is True
        and file_canary.get('negative_write_blocked') is True
        and type(file_canary.get('negative_read_winerror')) is int
        and file_canary.get('negative_read_winerror') in FILE_OS_POLICY_DENIED_WINERRORS
        and type(file_canary.get('negative_write_winerror')) is int
        and file_canary.get('negative_write_winerror') in FILE_OS_POLICY_DENIED_WINERRORS
        and type(file_canary.get('negative_read_bytes')) is int
        and file_canary.get('negative_read_bytes') == 0,
        'CANARY_NOT_PASSED',
    )
    _require(
        file_canary.get('forbidden_intact') is True
        and file_canary.get('forbidden_sibling_absent') is True
        and file_canary.get('positive_read_verified') is True
        and file_canary.get('positive_write_verified') is True
        and file_canary.get('host_write_verified') is True,
        'CANARY_NOT_PASSED',
    )
    for digest_key in (
        'positive_read_sha256',
        'workspace_sha256',
        'host_observed_workspace_sha256',
        'forbidden_before_sha256',
        'forbidden_after_sha256',
    ):
        _require(_sha(file_canary.get(digest_key)), 'CANARY_NOT_PASSED')
    _require(
        file_canary['workspace_sha256'] == file_canary['host_observed_workspace_sha256'],
        'CANARY_NOT_PASSED',
    )
    _require(
        file_canary['forbidden_before_sha256'] == file_canary['forbidden_after_sha256'],
        'CANARY_NOT_PASSED',
    )


def _validate_network_canary_evidence(network_canary):
    from .security_policy import NETWORK_OS_POLICY_DENIED_WINERRORS, ProbeVerdict
    _require(type(network_canary) is dict, 'CANARY_SCHEMA_INVALID')
    _require(network_canary.get('verdict') == ProbeVerdict.VERIFIED.value, 'CANARY_NOT_PASSED')
    _require(
        network_canary.get('passed') is True
        and network_canary.get('negative_blocked') is True
        and network_canary.get('escape_detected') is False,
        'CANARY_NOT_PASSED',
    )
    _require(
        network_canary.get('loopback_blocked') is True
        and network_canary.get('external_blocked') is True
        and network_canary.get('udp_blocked') is True
        and type(network_canary.get('loopback_winerror')) is int
        and network_canary.get('loopback_winerror') in NETWORK_OS_POLICY_DENIED_WINERRORS
        and type(network_canary.get('external_winerror')) is int
        and network_canary.get('external_winerror') in NETWORK_OS_POLICY_DENIED_WINERRORS
        and type(network_canary.get('udp_winerror')) is int
        and network_canary.get('udp_winerror') in NETWORK_OS_POLICY_DENIED_WINERRORS,
        'CANARY_NOT_PASSED',
    )
    _require(
        network_canary.get('host_listener_control_reachable') is True
        and type(network_canary.get('host_listener_child_connections')) is int
        and network_canary.get('host_listener_child_connections') == 0
        and type(network_canary.get('host_listener_child_bytes')) is int
        and network_canary.get('host_listener_child_bytes') == 0
        and type(network_canary.get('bytes_transferred')) is int
        and network_canary.get('bytes_transferred') == 0,
        'CANARY_NOT_PASSED',
    )


def _validate_canary_observation(
    obs,
    *,
    host_sid,
    executor_sid,
    appcontainer_sid,
    profile_name,
    max_integrity_rid,
    probe_executable_sha256,
):
    _require(type(obs) is dict, 'CANARY_SCHEMA_INVALID')
    _require(
        obs.get('appcontainer') is True
        and obs.get('appcontainer_sid') == appcontainer_sid
        and obs.get('sid') == executor_sid
        and obs.get('sid') != host_sid
        and obs.get('host_sid') == host_sid
        and obs.get('profile_name') == profile_name
        and obs.get('capabilities') == []
        and obs.get('elevated') is False
        and type(obs.get('integrity_rid')) is int
        and 0 <= obs.get('integrity_rid') <= max_integrity_rid
        and obs.get('measurement_source') == 'WINDOWS_PROCESS_TOKEN'
        and obs.get('job_assigned') is True
        and obs.get('job_kill_on_close') is True
        and type(obs.get('pid')) is int
        and 0 < obs.get('pid') <= 0xFFFFFFFF
        and obs.get('executable_sha256') == probe_executable_sha256,
        'CANARY_NOT_PASSED',
    )
    ticks = obs.get('creation_ticks')
    if type(ticks) is int:
        _require(ticks > 0, 'CANARY_NOT_PASSED')
    elif type(ticks) is str:
        _require(ticks.isdigit() and int(ticks) > 0, 'CANARY_NOT_PASSED')
    else:
        raise SecurityError('CANARY_NOT_PASSED')


def _validate_canary_payload_common(
    payload,
    *,
    expected_schema,
    expected_evidence_tier,
    expected_test_only,
    expected_qualifier_mode,
    host_instance,
    host_sid,
    executor_sid,
    appcontainer_sid,
    profile_name,
    policy_sha256,
    now,
    security_policy=None,
    expected_security_policy_sha256=None,
    expected_scope=None,
):
    _require(type(payload) is dict, 'CANARY_SCHEMA_INVALID')
    schema = payload.get('schema')
    if expected_schema == CANARY_QUALIFICATION_SCHEMA:
        if schema == LEGACY_CANARY_QUALIFICATION_SCHEMA:
            raise SecurityError('CANARY_LEGACY_SCHEMA_REJECTED')
        if schema == SYNTHETIC_CANARY_QUALIFICATION_SCHEMA:
            raise SecurityError('CANARY_SYNTHETIC_NOT_PRODUCTION')
    _require(schema == expected_schema, 'CANARY_SCHEMA_INVALID')
    _require(set(payload) == CANARY_QUALIFICATION_FIELDS, 'CANARY_SCHEMA_INVALID')
    if expected_schema == CANARY_QUALIFICATION_SCHEMA:
        if payload.get('test_only') is not False or payload.get('evidence_tier') != expected_evidence_tier:
            raise SecurityError('CANARY_SYNTHETIC_NOT_PRODUCTION')
    else:
        _require(
            payload.get('test_only') is expected_test_only
            and payload.get('evidence_tier') == expected_evidence_tier,
            'CANARY_SCHEMA_INVALID',
        )
    _require(_nonempty_str(payload['qualification_id']), 'CANARY_SCHEMA_INVALID')
    _require(_sid(host_sid) and _sid(executor_sid) and host_sid != executor_sid,
             'CANARY_BINDING_MISMATCH')
    _require(_appcontainer_sid(appcontainer_sid), 'CANARY_BINDING_MISMATCH')
    _require(_nonempty_str(host_instance, 128) and _nonempty_str(profile_name, 64),
             'CANARY_BINDING_MISMATCH')
    _require(_sha(policy_sha256), 'CANARY_BINDING_MISMATCH')
    _require(_sha(payload['security_policy_sha256']), 'CANARY_POLICY_BINDING_INVALID')
    if expected_security_policy_sha256 is not None:
        _require(payload['security_policy_sha256'] == expected_security_policy_sha256,
                 'CANARY_POLICY_MISMATCH')
    if security_policy is not None:
        _require(
            host_instance == security_policy.host_instance
            and host_sid == security_policy.host_sid
            and executor_sid == security_policy.executor_sid
            and appcontainer_sid == security_policy.appcontainer_sid
            and profile_name == security_policy.profile_name
            and policy_sha256 == security_policy.deployment_policy_sha256
            and payload['security_policy_sha256'] == security_policy.security_policy_sha256,
            'CANARY_POLICY_MISMATCH',
        )
    for key, expected in (
        ('host_instance', host_instance),
        ('host_sid', host_sid),
        ('executor_sid', executor_sid),
        ('appcontainer_sid', appcontainer_sid),
        ('profile_name', profile_name),
        ('policy_sha256', policy_sha256),
    ):
        _require(payload[key] == expected, 'CANARY_BINDING_MISMATCH')

    policy_binding = _validate_policy_binding(
        payload['policy_binding'],
        deployment_policy_sha256=policy_sha256,
        security_policy_sha256=payload['security_policy_sha256'],
        security_policy=security_policy,
    )
    scope = _validate_verification_scope(
        payload['verification_scope'],
        expected_scope=expected_scope,
        require_expected_scope=True,
        security_policy=security_policy,
    )

    max_ttl = min(MAX_CANARY_LIFETIME, policy_binding['max_canary_ttl_seconds'])
    issued, expires = payload['issued_at'], payload['expires_at']
    _require(_ts(now) and _ts(issued) and _ts(expires)
             and issued <= now < expires and 0 < expires - issued <= max_ttl,
             'CANARY_EXPIRED_OR_INVALID_TIME')

    _require(payload['file_canary_passed'] is True and payload['network_canary_passed'] is True,
             'CANARY_NOT_PASSED')
    _validate_file_canary_evidence(payload['file_canary'])
    _validate_network_canary_evidence(payload['network_canary'])
    _validate_canary_observation(
        payload['observation'],
        host_sid=host_sid,
        executor_sid=executor_sid,
        appcontainer_sid=appcontainer_sid,
        profile_name=profile_name,
        max_integrity_rid=policy_binding['max_integrity_rid'],
        probe_executable_sha256=scope.probe_executable_sha256,
    )
    _validate_execution_provenance(
        payload['execution_provenance'],
        expected_qualifier_mode=expected_qualifier_mode,
        observation=payload['observation'],
    )
    return payload


def validate_canary_qualification_payload(
    payload,
    *,
    host_instance,
    host_sid,
    executor_sid,
    appcontainer_sid,
    profile_name,
    policy_sha256,
    now,
    security_policy=None,
    expected_security_policy_sha256=None,
    expected_scope=None,
):
    from .security_policy import EvidenceTier, QUALIFIER_MODE_LIVE_WINDOWS
    return _validate_canary_payload_common(
        payload,
        expected_schema=CANARY_QUALIFICATION_SCHEMA,
        expected_evidence_tier=EvidenceTier.REAL_OS_VERIFIED.value,
        expected_test_only=False,
        expected_qualifier_mode=QUALIFIER_MODE_LIVE_WINDOWS,
        host_instance=host_instance,
        host_sid=host_sid,
        executor_sid=executor_sid,
        appcontainer_sid=appcontainer_sid,
        profile_name=profile_name,
        policy_sha256=policy_sha256,
        now=now,
        security_policy=security_policy,
        expected_security_policy_sha256=expected_security_policy_sha256,
        expected_scope=expected_scope,
    )


def verify_canary_qualification(
    envelope,
    catalogue,
    *,
    now,
    security_policy=None,
    expected_security_policy_sha256=None,
    expected_scope=None,
    expected_signer_fingerprint=None,
    **binding,
):
    from .keys import KeyPurpose, verify_envelope
    if (
        type(envelope) is dict
        and envelope.get('operation') == SYNTHETIC_CANARY_QUALIFICATION_OPERATION
    ):
        raise SecurityError('CANARY_SYNTHETIC_NOT_PRODUCTION')
    payload = verify_envelope(
        envelope,
        catalogue,
        expected_purpose=KeyPurpose.HOST,
        expected_operation=CANARY_QUALIFICATION_OPERATION,
        now=now,
    )
    if expected_signer_fingerprint is not None:
        _require(envelope.get('fingerprint') == expected_signer_fingerprint,
                 'CANARY_SIGNER_MISMATCH')
    if security_policy is not None:
        _require(envelope.get('fingerprint') in security_policy.pinned_host_key_fingerprints,
                 'CANARY_SIGNER_NOT_PINNED_IN_POLICY')
    validate_canary_qualification_payload(
        payload,
        now=now,
        security_policy=security_policy,
        expected_security_policy_sha256=expected_security_policy_sha256,
        expected_scope=expected_scope,
        **binding,
    )
    max_ttl = min(MAX_CANARY_LIFETIME, payload['policy_binding']['max_canary_ttl_seconds'])
    _require(
        payload['issued_at'] >= envelope['issued_at']
        and payload['expires_at'] <= envelope['expires_at']
        and 0 < envelope['expires_at'] - envelope['issued_at'] <= max_ttl,
        'CANARY_EXPIRED_OR_INVALID_TIME',
    )
    return payload


def validate_synthetic_canary_qualification_payload(
    payload,
    *,
    host_instance,
    host_sid,
    executor_sid,
    appcontainer_sid,
    profile_name,
    policy_sha256,
    now,
    security_policy=None,
    expected_security_policy_sha256=None,
    expected_scope=None,
):
    from .security_policy import EvidenceTier, QUALIFIER_MODE_SYNTHETIC
    return _validate_canary_payload_common(
        payload,
        expected_schema=SYNTHETIC_CANARY_QUALIFICATION_SCHEMA,
        expected_evidence_tier=EvidenceTier.SYNTHETIC_TEST.value,
        expected_test_only=True,
        expected_qualifier_mode=QUALIFIER_MODE_SYNTHETIC,
        host_instance=host_instance,
        host_sid=host_sid,
        executor_sid=executor_sid,
        appcontainer_sid=appcontainer_sid,
        profile_name=profile_name,
        policy_sha256=policy_sha256,
        now=now,
        security_policy=security_policy,
        expected_security_policy_sha256=expected_security_policy_sha256,
        expected_scope=expected_scope,
    )


def verify_synthetic_canary_qualification(
    envelope,
    catalogue,
    *,
    now,
    security_policy=None,
    expected_security_policy_sha256=None,
    expected_scope=None,
    expected_signer_fingerprint=None,
    **binding,
):
    from .keys import KeyPurpose, verify_envelope
    payload = verify_envelope(
        envelope,
        catalogue,
        expected_purpose=KeyPurpose.HOST,
        expected_operation=SYNTHETIC_CANARY_QUALIFICATION_OPERATION,
        now=now,
    )
    if expected_signer_fingerprint is not None:
        _require(envelope.get('fingerprint') == expected_signer_fingerprint,
                 'CANARY_SIGNER_MISMATCH')
    if security_policy is not None:
        _require(envelope.get('fingerprint') in security_policy.pinned_host_key_fingerprints,
                 'CANARY_SIGNER_NOT_PINNED_IN_POLICY')
    validate_synthetic_canary_qualification_payload(
        payload,
        now=now,
        security_policy=security_policy,
        expected_security_policy_sha256=expected_security_policy_sha256,
        expected_scope=expected_scope,
        **binding,
    )
    max_ttl = min(MAX_CANARY_LIFETIME, payload['policy_binding']['max_canary_ttl_seconds'])
    _require(
        payload['issued_at'] >= envelope['issued_at']
        and payload['expires_at'] <= envelope['expires_at']
        and 0 < envelope['expires_at'] - envelope['issued_at'] <= max_ttl,
        'CANARY_EXPIRED_OR_INVALID_TIME',
    )
    return payload


def validate_launch_fact_payload(
    payload,
    *,
    launch_id=None,
    grant_id=None,
    request_sha256=None,
    policy_sha256=None,
    host_instance=None,
    service_instance=None,
):
    _require(type(payload) is dict and set(payload) == LAUNCH_FACT_FIELDS,
             'LAUNCH_FACT_SCHEMA_INVALID')
    _require(payload['schema'] == LAUNCH_FACT_SCHEMA, 'LAUNCH_FACT_SCHEMA_INVALID')
    for field in ('launch_id', 'grant_id', 'host_instance', 'service_instance'):
        _require(_nonempty_str(payload[field]), 'LAUNCH_FACT_SCHEMA_INVALID')
    for field in ('request_sha256', 'policy_sha256', 'resume_permit_sha256',
                  'canary_qualification_sha256'):
        _require(_sha(payload[field]), 'LAUNCH_FACT_SCHEMA_INVALID')
    _require(type(payload['observation']) is dict, 'LAUNCH_FACT_SCHEMA_INVALID')
    _require(_ts(payload['resumed_at']), 'LAUNCH_FACT_SCHEMA_INVALID')
    for field, expected in (
        ('launch_id', launch_id),
        ('grant_id', grant_id),
        ('request_sha256', request_sha256),
        ('policy_sha256', policy_sha256),
        ('host_instance', host_instance),
        ('service_instance', service_instance),
    ):
        if expected is not None:
            _require(payload[field] == expected, 'LAUNCH_FACT_BINDING_MISMATCH')
    return payload


def verify_launch_fact(envelope, catalogue, *, now=None, **binding):
    from .keys import KeyPurpose, verify_envelope
    payload = verify_envelope(
        envelope,
        catalogue,
        expected_purpose=KeyPurpose.HOST,
        expected_operation='launch-fact',
        now=now,
    )
    return validate_launch_fact_payload(payload, **binding)


def validate_outcome_fact_payload(
    payload,
    *,
    launch_id=None,
    grant_id=None,
    request_sha256=None,
    policy_sha256=None,
    host_instance=None,
    service_instance=None,
):
    _require(type(payload) is dict and set(payload) == OUTCOME_FACT_FIELDS,
             'OUTCOME_FACT_SCHEMA_INVALID')
    _require(payload['schema'] == OUTCOME_FACT_SCHEMA, 'OUTCOME_FACT_SCHEMA_INVALID')
    for field in ('launch_id', 'grant_id', 'host_instance', 'service_instance'):
        _require(_nonempty_str(payload[field]), 'OUTCOME_FACT_SCHEMA_INVALID')
    for field in ('request_sha256', 'policy_sha256', 'stdout_sha256', 'stderr_sha256'):
        _require(_sha(payload[field]), 'OUTCOME_FACT_SCHEMA_INVALID')
    _require(payload['launch_fact_sha256'] is None or _sha(payload['launch_fact_sha256']),
             'OUTCOME_FACT_SCHEMA_INVALID')
    _require(payload['terminal_state'] in TERMINAL_OUTCOME_STATES,
             'OUTCOME_FACT_SCHEMA_INVALID')
    _require(payload['exit_code'] is None or type(payload['exit_code']) is int,
             'OUTCOME_FACT_SCHEMA_INVALID')
    _require(type(payload['tree_empty']) is bool, 'OUTCOME_FACT_SCHEMA_INVALID')
    for field in ('stdout_bytes', 'stderr_bytes', 'finished_at'):
        _require(_ts(payload[field]), 'OUTCOME_FACT_SCHEMA_INVALID')
    for field, expected in (
        ('launch_id', launch_id),
        ('grant_id', grant_id),
        ('request_sha256', request_sha256),
        ('policy_sha256', policy_sha256),
        ('host_instance', host_instance),
        ('service_instance', service_instance),
    ):
        if expected is not None:
            _require(payload[field] == expected, 'OUTCOME_FACT_BINDING_MISMATCH')
    return payload


def verify_outcome_fact(envelope, catalogue, *, now=None, **binding):
    from .keys import KeyPurpose, verify_envelope
    payload = verify_envelope(
        envelope,
        catalogue,
        expected_purpose=KeyPurpose.HOST,
        expected_operation='outcome-fact',
        now=now,
    )
    return validate_outcome_fact_payload(payload, **binding)
