# Isolation limits and refusal matrix

This document is deliberately narrower than a marketing claim. The code can
prove process lifecycle control and measured principal identity. It cannot
prove a complete filesystem/network security boundary in the offline
environment used here.

## 1. Modes

`src/launch_broker/isolation.py` recognizes three modes:

| Mode | Intended meaning | Allowed claim when every required measurement passes |
|---|---|---|
| `TEST_ONLY_SAME_USER` | offline synthetic worker, same OS principal | `PROCESS_LIFECYCLE_ONLY_NOT_A_SANDBOX` |
| `TEST_ONLY_LOW_PRIVILEGE` | test-only separate principal, with measured identity | `PRINCIPAL_SEPARATION_ONLY_NOT_A_SANDBOX` |
| `REAL_LOW_PRIVILEGE` | production low-privilege worker | `SECURITY_SANDBOX_VERIFIED` |

A claim is derived from measured evidence, never from a config boolean. The
fixture identity or a test's `TEST_ONLY` label is not evidence. A pid written
into a JSON file is not evidence.

## 2. `REAL_LOW_PRIVILEGE` refusal chain

The policy checks, in order, all of the following:

1. the executor principal differs from the Host principal;
2. the target account exists (Windows account lookup / Linux passwd entry);
3. the process lifecycle object is supported (Job Object / cgroup or a
   documented process-group control);
4. on Windows, the executor token is restricted and its integrity is lower
   than the Host's;
5. a filesystem boundary is `VERIFIED` with a 64-hex evidence digest;
6. a network boundary is `VERIFIED` with a 64-hex evidence digest;
7. `test_only` is false and the key provider is a production provider.

Even if all seven pass, the current build returns
`PRODUCTION_KEY_PROVIDER_ABSENT` or `TEST_ONLY_KEY_MODE_CANNOT_CLAIM_REAL`.
Therefore a REAL launch is refused in this workspace. This is intentional:
the safe answer to “no real sandbox available” is refusal, not a fabricated
sandbox flag.

Representative refusal codes:

- `REAL_WORKER_MODE_REFUSED`
- `NO_MEASURED_PRINCIPAL_SEPARATION`
- `EXECUTOR_PRINCIPAL_NOT_MEASURED`
- `EXECUTOR_TOKEN_NOT_RESTRICTED`
- `JOB_OBJECT_IS_NOT_A_SANDBOX`
- `NO_VERIFIED_FILESYSTEM_BOUNDARY`
- `NO_VERIFIED_NETWORK_BOUNDARY`
- `ISOLATION_EVIDENCE_NOT_OS_MEASURED`
- `TEST_ONLY_ESCALATION`
- `TEST_ONLY_KEY_MODE_CANNOT_CLAIM_REAL`

## 3. Windows: what was actually measured

- Job Object: `CreateJobObjectW`, `SetInformationJobObject` with
  `JOB_OBJECT_LIMIT_ACTIVE_PROCESS | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION |
  JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (the last flag is configurable for crash
  tests), `AssignProcessToJobObject`, `TerminateJobObject`,
  `QueryInformationJobObject` basic accounting. Child cleanup is measured by
  `tree_source=JOB_OBJECT_BASIC_ACCOUNTING`.
- Token: `OpenProcessToken`, `GetTokenInformation(TokenUser)`,
  `TokenIntegrityLevel`, `TokenRestrictedSids`, `TokenSessionId`,
  `TokenIsAppContainer`; `QueryFullProcessImageNameW`.
- Restricted-token probe: `CreateRestrictedToken` + low integrity succeeded
  on this host. A spawned worker was measured `integrity=LOW` but remained
  the same SID. It exited with `STATUS_DLL_INIT_FAILED` (0xC0000142), so this
  path did **not** produce a working isolated worker. It is recorded as
  `TEST_ONLY`, claim `PROCESS_LIFECYCLE_ONLY_NOT_A_SANDBOX`.
- Dedicated account probe: account lookup correctly returned
  `EXECUTOR_ACCOUNT_ABSENT` for a deliberately nonexistent account; no account,
  service, logon right, or ACL was created or changed.
- `WindowsDedicatedAccountBackend` implements `CreateProcessAsUserW`, but a
  real low-privilege account + service test is **not run**. It requires a
  dedicated environment approval.
- There is no measured filesystem isolation and no measured network isolation.
  The Job Object alone is explicitly marked `is_sandbox=False`.

## 4. Linux: what was actually measured

- WSL Ubuntu 22.04, uid 1000, Python 3.10.12.
- `posix-process-group`: `Popen(start_new_session=True)`, `/proc` UID,
  starttime, and process-group measurement, `killpg`, and `/proc` group
  scanning. Normal, nonzero, timeout, and child-cleanup tests passed.
- cgroup v2 exists but is not delegated to this user (`0::/`). Probe returns
  `REQUIRES_ROOT` (permission denied creating `/sys/fs/cgroup/ah30-probe-*`).
  `LinuxUidCgroupBackend` is implemented but a real distinct-UID cgroup run is
  **not executed**.
- `linux-systemd-scope` probe only; returns
  `SYSTEMD_SCOPE_REQUIRES_APPROVAL`. It never calls `systemd-run` without
  approval.
- `cgroup.kill` was not usable in this WSL instance. This is a real
  environmental limitation, not a reason to mark the path verified.
- Same-UID process-group control is `TEST_ONLY_SAME_USER`, not a sandbox.

## 5. Non-negotiables

- No configuration flag (`sandbox=true`, `isolated=true`, etc.) can create
  `OS_MEASURED` evidence.
- No test fixture identity, `test_only=True` string, or invented PID can stand
  in for an OS handle measurement.
- A Job Object or cgroup is process-tree/resource lifecycle control; neither
  is a complete filesystem or network sandbox.
- A real low-privilege account, a Windows service, a delegated cgroup, or a
  systemd scope must be approved and tested in a dedicated environment before
  any REAL claim.

## 6. Explicitly out of scope in this task

- Creating/modifying system accounts, services, ACLs, logon rights, or
  security policy.
- Opening a real network boundary or firewall rule.
- Running model, MCP, Codex, or any real external command payload.
- Production key management; the current key provider is test-only.
