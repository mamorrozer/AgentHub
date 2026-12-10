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


CANARY_QUALIFICATION_SCHEMA = 'agenthub.production-canary-qualification/1'
MAX_CANARY_LIFETIME = 86400
CANARY_QUALIFICATION_FIELDS = frozenset((
    'schema', 'qualification_id', 'host_instance', 'host_sid', 'executor_sid',
    'appcontainer_sid', 'profile_name', 'policy_sha256', 'file_canary',
    'network_canary', 'file_canary_passed', 'network_canary_passed',
    'observation', 'issued_at', 'expires_at',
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
):
    _require(type(payload) is dict and set(payload) == CANARY_QUALIFICATION_FIELDS,
             'CANARY_SCHEMA_INVALID')
    _require(payload['schema'] == CANARY_QUALIFICATION_SCHEMA, 'CANARY_SCHEMA_INVALID')
    _require(_nonempty_str(payload['qualification_id']), 'CANARY_SCHEMA_INVALID')
    _require(_sid(host_sid) and _sid(executor_sid) and host_sid != executor_sid,
             'CANARY_BINDING_MISMATCH')
    _require(_appcontainer_sid(appcontainer_sid), 'CANARY_BINDING_MISMATCH')
    _require(_nonempty_str(host_instance, 128) and _nonempty_str(profile_name, 64),
             'CANARY_BINDING_MISMATCH')
    _require(_sha(policy_sha256), 'CANARY_BINDING_MISMATCH')
    for key, expected in (
        ('host_instance', host_instance),
        ('host_sid', host_sid),
        ('executor_sid', executor_sid),
        ('appcontainer_sid', appcontainer_sid),
        ('profile_name', profile_name),
        ('policy_sha256', policy_sha256),
    ):
        _require(payload[key] == expected, 'CANARY_BINDING_MISMATCH')

    issued, expires = payload['issued_at'], payload['expires_at']
    _require(_ts(now) and _ts(issued) and _ts(expires)
             and issued <= now < expires and 0 < expires - issued <= MAX_CANARY_LIFETIME,
             'CANARY_EXPIRED_OR_INVALID_TIME')

    file_canary = payload['file_canary']
    network_canary = payload['network_canary']
    _require(type(file_canary) is dict and type(network_canary) is dict, 'CANARY_SCHEMA_INVALID')
    _require(payload['file_canary_passed'] is True
             and file_canary.get('negative_blocked') is True
             and file_canary.get('positive_allowed') is True
             and file_canary.get('passed') is True,
             'CANARY_NOT_PASSED')
    _require(payload['network_canary_passed'] is True
             and network_canary.get('negative_blocked') is True
             and network_canary.get('passed') is True,
             'CANARY_NOT_PASSED')

    obs = payload['observation']
    _require(type(obs) is dict, 'CANARY_SCHEMA_INVALID')
    _require(obs.get('appcontainer') is True
             and obs.get('appcontainer_sid') == appcontainer_sid
             and obs.get('sid') == executor_sid
             and obs.get('capabilities') == [],
             'CANARY_NOT_PASSED')
    return payload


def verify_canary_qualification(envelope, catalogue, *, now, **binding):
    from .keys import KeyPurpose, verify_envelope
    payload = verify_envelope(
        envelope,
        catalogue,
        expected_purpose=KeyPurpose.HOST,
        expected_operation='canary-qualification',
        now=now,
    )
    validate_canary_qualification_payload(payload, now=now, **binding)
    _require(payload['issued_at'] >= envelope['issued_at']
             and payload['expires_at'] <= envelope['expires_at'],
             'CANARY_EXPIRED_OR_INVALID_TIME')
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
