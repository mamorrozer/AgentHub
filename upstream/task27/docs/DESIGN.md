# A6.3 Design — Trusted Worker Launch

Status: implementation complete for offline `TEST_ONLY` verification. This
material does not establish production isolation.

## 1. Versioned protocol

`src/launch_broker/version.py` pins:

- `VERSION = "1.0.0"`
- `PROTOCOL_VERSION = "ah-launch-broker/1.0.0"`
- three canonical domains: `AH-A6-LAUNCH-GRANT`, `AH-A6-LAUNCH-FACT`,
  `AH-A6-OUTCOME-FACT`.

`src/launch_broker/canonical.py` performs the single canonicalization step.
The signed Grant, the Host launch fact and the OutcomeFact are all constructed
from canonical bytes; no post-signing field rewriting is allowed.

`src/launch_broker/crypto.py` signs and verifies Ed25519 signatures in two
projections over the same canonical body:

| Projection | Encoding | Consumer |
|---|---|---|
| RC1-compatible hex | 64-byte hex string | RC1 `HostFactStore.record_launch_fact` |
| A6 b64url | URL-safe base64 | A6 `protocol.verify_host_launch_fact` |

The dual projection is not a second fact. It is the same body encoded for two
existing verifier ecosystems. `src/launch_broker/protocol.py` refuses
`NOT_OS_MEASURED` evidence and refuses any body whose `test_only` flag is incoherent
with its execution mode.

## 2. Authority — task and attempt first

`AuthorityLifecycle.prepare(request, test_only)` (in
`src/launch_broker/authority.py`) creates the durable task and attempt before a
Grant exists:

1. `store.create_task(...)` and `store.create_attempt(...)` produce a durable
   `attempt_id`.
2. `WorkPaths` creates the attempt work directory and output directory.
3. The request is canonicalized into the signed Grant body (`argv_sha256`,
   `env_sha256`, `cwd`, `executable_sha256`, executor identity/SID, timeout,
   `execution_mode`, `test_only`).
4. The Grant is signed and persisted with a single-use `unused` state.
5. `ledger.reserve(...)` records the budget reservation and the attempt moves
   to `WAITING_FOR_HOST`.

`AuthorityLifecycle.accept(launch_result, outcome_result)` is the only path that
moves an attempt from launch evidence to Reviewer. It verifies the Host signature,
the Grant binding, the process observation and the outcome binding before
touching budget state.

## 3. Host — verify, consume, spawn, measure, sign

`HostBroker` (`src/launch_broker/host.py`) exposes:

```text
verify(signed_grant, request) -> Grant
decide_isolation(grant) -> PolicyDecision
authorize(signed_grant, request) -> authorization result
launch(signed_grant, request) -> LaunchReceipt
monitor(auth, timeout_seconds=None) -> OutcomeReceipt
reattach(launch_id) -> LaunchReceipt
recover() -> recovery report
status(launch_id) -> durable status
```

The actual order in `authorize` + `launch` is:

1. Verify the Grant signature against `authority_public` and verify
   `issuer == "AH-AUTHORITY"`, `audience == "AH-HOST"`.
2. Verify every request field against the signed Grant. No request field may
   change after authorization.
3. Evaluate measured isolation evidence. `REAL_LOW_PRIVILEGE` is refused before
   any Grant consumption if the evidence is incomplete; see
   `docs/ISOLATION_LIMITS.md`.
4. Atomically consume the one-time Grant. `BrokerStore.consume_grant` uses
   `BEGIN IMMEDIATE` plus a conditional `UPDATE ... WHERE state='unused'`;
   exactly one caller can observe `GRANT_CONSUMED`.
5. Persist an `intent` before process creation. A crash here leaves a durable
   `CONSUMED` intent and no PID; recovery must return `UNKNOWN_BEFORE_SPAWN`.
6. Bind the full launch tuple: argv, env, cwd, executable path, executable
   SHA-256, executor identity/SID, timeout. The executable is opened and
   hash-checked before the child is created.
7. Create the process in a suspended state, assign it to the lifecycle object,
   measure it, then resume it. See sections 4 and 5.
8. Append a durable journal record and fsync it before signing/persisting the
   LaunchFact. A launch is not reported `STARTED` until both journal and fact
   are durable.
9. Monitor exit, stdout/stderr, artifact SHA-256, tree emptiness, timeout, and
   produce a signed OutcomeFact.

A failed pre-start condition still produces a signed `started=false`
LaunchFact with `observation_source=OS_PRESTART`; it is never converted into a
`STARTED` fact. A persistence failure after a successful create is reported as
`UNKNOWN`, not patched into a synthetic success.

## 4. LaunchFact — measured, not assigned

`src/launch_broker/facts.py` defines `ProcessObservation` with a private seal
object. `make_observation(seal=SEAL, ...)` is only called by backend
implementations. `validate()` requires for a started fact:

- `evidence_grade == "OS_MEASURED"`
- `observation_source` is `OS_HANDLE` on Windows or `OS_PROC` on Linux;
- `pid > 0`, `creation_ticks > 0`;
- a non-empty token SID and image path;
- A6 `started=true` and `test_only=true` where the mode is test-only.

For a not-started fact it requires `pid=0`, `observation_source=OS_PRESTART`,
`observation_source_detail=OS_PRESTART_CHECK`, and a non-empty reason. A caller
cannot construct a started fact from a bare integer PID or an arbitrary object;
the private seal causes `FORGED_PROCESS_OBSERVATION`.

Windows creation time is measured through `GetProcessTimes` and retained as
100 ns FILETIME (`process_creation_filetime`) plus a derived second-level UTC
string for the RC1-compatible projection. Linux uses `/proc/<pid>/stat`
field 22 starttime ticks plus a boot-time-derived UTC string.

## 5. Windows process lifecycle

`src/launch_broker/backends/winapi.py` uses direct Win32 calls rather than
`subprocess.Popen`:

- `CreateProcessW` with `CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT |
  CREATE_NO_WINDOW`, explicit argv, environment block, and an explicit cwd.
- `CreateJobObjectW` + `SetInformationJobObject` (active-process limit and
  kill-on-job-close), then `AssignProcessToJobObject` while the child is
  suspended.
- `GetProcessTimes`, `OpenProcessToken`, `GetTokenInformation`, and
  `QueryFullProcessImageNameW` for the observation while suspended.
- `ResumeThread` only after assignment and measurement.
- stdout/stderr are inheritable files opened by the Host, not anonymous
  pipes. On Host crash the child writes to durable files instead of dying
  from a broken pipe.
- `TerminateJobObject`/`TerminateProcess` for timeout and tree cleanup.
- `OpenProcess` + `GetProcessTimes` creation-tick comparison on reattach to
  reject PID reuse. Reattach never spawns; it either re-attaches to the
  existing process/job or returns `UNKNOWN_PROCESS_GONE`.

Job Object flags are lifecycle and resource accounting. They are not a
filesystem or network sandbox. `capability.is_sandbox` is always false for
this backend, and the fact claim is
`PROCESS_LIFECYCLE_ONLY_NOT_A_SANDBOX`.

`WindowsRestrictedTokenBackend` additionally applies a restricted token with
low integrity. The offline probe measured `executor_integrity_level=LOW`
while the SID remained the same as the Host's. The spawned worker then exited
with `STATUS_DLL_INIT_FAILED` (`0xC0000142`), so this path is recorded as
`TEST_ONLY` and is not treated as a functioning isolated worker or as a
promotion to REAL. It does demonstrate that the measurement path sees a
different token integrity level; it does not demonstrate filesystem or
network isolation.

`WindowsDedicatedAccountBackend` adds measured account lookup and
`CreateProcessAsUserW` with an explicit token. Creating a real low-privilege
account, granting logon rights, and running a service are deliberately
**not** performed here; they require the dedicated-environment approval.

## 6. Linux process lifecycle

`src/launch_broker/backends/posix.py` exposes three backends:

| Backend | Control | Isolation claim |
|---|---|---|
| `posix-process-group` | `Popen(start_new_session=True)`, `/proc` UID/starttime/pgrp measurement, `killpg`, process-group scan | lifecycle only |
| `linux-uid-cgroup` | cgroup v2 `cgroup.procs`, `cgroup.kill`, UID/GID target, `/proc` measurement | lifecycle only unless cgroup evidence is real |
| `linux-systemd-scope` | probe for `systemd-run`; never executes without approval | `SYSTEMD_SCOPE_REQUIRES_APPROVAL` |

The WSL test environment is same-UID (`uid=1000`) and cgroup v2 is not delegated
to the user. Therefore the actual Linux tests only prove the same-UID process
group path plus fail-closed cgroup/systemd probes. A real distinct UID or a
delegated cgroup is not simulated, and no config boolean is accepted as
evidence.

## 7. State and budget semantics

`BrokerStore` stores tasks, grants, attempts, intents, launches, outcomes,
reviews and journal in SQLite. Key rules:

- Grant consumption is single-winner.
- `UNKNOWN` never releases reserved budget. A later restart cannot silently
  release or re-run it.
- `NOT_STARTED` release is allowed only after dual signature verification
  proves the fact is genuinely not started.
- `REPLAYED` becomes `UNKNOWN`, not a second launch.
- `FAILED`/timeout keep used budget; `SUCCEEDED` moves through artifact
  verification and Reviewer.
- Recovery reads durable state and reattaches; it never calls `launch`.

## 8. Reviewer handoff

Only after a verified `SUCCEEDED` OutcomeFact with `tree_empty=true` and a
re-hashed artifact does `AuthorityLifecycle.accept` call `check_artifact`,
create a review request, and run `SyntheticReviewer`. The test-only terminal
state is `REVIEW_ACCEPTED_TEST_ONLY`. A failed artifact or a non-empty tree
ends `FAILED`/`UNKNOWN` and never enters the accepted path.

## 9. Integration surfaces

- RC1 compatibility: `src/integration/rc1_adapter.py` writes the same
  canonical body into RC1 `AuthorityGrantStore` and `HostFactStore`, while
  independently verifying with RC1 `launch_protocol.verify_host_launch_fact`.
- TASK25: `patch/task25_launch_bridge.patch` adds
  `src/launch_bridge.py` and `OutboxGateBridge.accept_with_launch`. It consumes
  only a verified `REVIEW_ACCEPTED_TEST_ONLY` result with matching facts,
  and writes a `TEST_ONLY` outbox record. It is a projection, not a second
  execution path.
