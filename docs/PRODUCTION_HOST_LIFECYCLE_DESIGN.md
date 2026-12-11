# Production Host lifecycle hardening design

**Branch:** `feat/v05-host-lifecycle-hardening`
**Base:** AGY A2 final delivery `cc9a9c8d915bc56eb1cfbae1439fee31a5621575`
**Production qualification:** remains `BLOCKED` without real deployment dependencies and an independently operated replay anchor.

## Design boundary

This branch consumes the A2 qualification API. It does not modify
`agenthub_host/security_policy.py`, `agenthub_host/canaries.py`, or the A2
qualification protocol in `agenthub_host/protocol.py`. Any required change to
those contracts goes to the coordinator as an interface note.

Production admission requires a pinned `DeploymentSecurityPolicy`, an explicit
nine-field `VerificationScope`, a live `CanaryQualificationGate.evaluate()`
result with `REAL_OS_VERIFIED`, a Host key fingerprint present in both the
caller-pinned Host `TrustCatalogue` and policy, and all runtime providers. A
`SYNTHETIC_TEST` result can only support synthetic tests and must never produce
production READY.

## Lifecycle state machine

```text
CONSUMED -> PREPARING -> PREPARED -> STARTING -> RUNNING
    |           |           |          |          |
    +-----------+-----------+----------+----------+--> UNKNOWN
                                               RUNNING -> SUCCEEDED | FAILED
                                               RUNNING -> CANCELLING
                                               CANCELLING -> CANCELLED | TIMEOUT
                                               CANCELLING -> UNKNOWN
```

- A grant and dispatch nonce are durably consumed before their operation runs.
- `PREPARED` means the child is suspended, assigned to its private Job, and a
  signed resume permit is durably recorded.
- `RUNNING` is recorded with the signed Launch Fact after resume and identity
  remeasurement. If that persistence is uncertain, the result is `UNKNOWN`.
- Success/failure requires both the primary process exit and an empty Job.
  Timeout applies to the whole Job even when the primary process has exited.
- Cancellation/timeout becomes a verified terminal fact only after the Job is
  observed empty. Failed cleanup retains owned handles where possible and
  records `UNKNOWN`; it never claims cancellation success.
- On restart, any prior-service active state becomes `UNKNOWN`. There is no
  automatic retry from `UNKNOWN`, `NOT_STARTED`, or a consumed grant.
- The signed Outcome Fact and its terminal journal transition are persisted
  together. Signing or storage failure cannot leave a successful terminal
  ledger row without its corresponding fact.

## A2 interface map

| A2 owner interface | Production Host consumer |
|---|---|
| `DeploymentSecurityPolicy.from_dict()`, `security_policy_sha256`, `matches_deployment()`, `pinned_host_key_fingerprints` | Service pins and loads policy; Broker binds policy to Deployment and Host key. |
| `VerificationScope.from_dict()`, `from_paths()`, `compare()` | Service loads a separately pinned expected scope; Windows preflight, Broker, and L01 require exact equality. No default scope is accepted. |
| `CanaryQualificationGate.evaluate(canary_proof, host_catalogue, security_policy, now, expected_scope, executor_token_handle)` | Broker Doctor and Windows preflight call the live gate without bypass flags or caller-supplied identity strings. They preserve its exact blocker codes and require `REAL_OS_VERIFIED`. |
| `CanaryQualificationGate.evaluate_synthetic()` | Test-only paths; its `production_eligible=False` result is rejected by Broker production admission and L01. |
| A2 proof fields `qualification_id`, `security_policy_sha256`, `verification_scope`, `execution_provenance` | Broker pins the verified proof digest at prepare and checks the same proof, policy, scope, signer and expiry at start. L01 verifies the qualification ID and policy digest from the signed READY response. |

## External replay anchor contract

`ReplayJournal` gains an injected anchor interface with a stable journal ID,
monotonic sequence, previous-head compare, fresh per-call challenge nonces,
signed append receipts, and explicit rollback/mismatch results. Signed reads and
appends must echo the request challenge, preventing replay of an unexpired old
head receipt. The anchor uses a separate
`KeyPurpose.REPLAY_ANCHOR` key and caller-pinned `TrustCatalogue`; signed head and
append envelopes are checked for exact journal/sequence/hash binding and a
60-second maximum lifetime. No self-reported `production_trusted` flag is used.
A local SQLite hash chain is not a rollback anchor. Disposable test keys exercise
the signature and mismatch paths but cannot serve as a deployed trust root. The
service has no real anchor adapter or independently pinned anchor catalogue in
this candidate; absent deployment infrastructure therefore remains `BLOCKED`.

If database and anchor checkpoints disagree, the journal refuses new grants,
dispatch, and state transitions. Recovery never restores consumed authorizations
from a database snapshot.

## IPC and service readiness

- All dispatch actions except Doctor require the exact current
  `service_instance`; broker lifecycle methods enforce it too.
- Dispatch nonces are durable through the signed request validity window. If
  persistence is unavailable or capacity is exhausted, the request is refused.
- Named Pipe connect/read/write/flush operations use explicit deadlines and
  cancellable I/O. Stop cancels pending I/O and succeeds only after the serving
  thread exits and owned handles close.
- Authority receives only the required generic read/write rights; Host keeps
  the server rights required to create and own the pipe.
- Service startup loads pinned Deployment, Security Policy, Verification Scope,
  trust catalogues and existing journal, then obtains Grant, Executor Token,
  Executable Pin and replay-anchor providers. Missing dependencies block.
  Dispatch health is measured after actual pipe startup before SCM reports
  `RUNNING`.
- Startup failure rolls back acquired resources. Stop failure remains visible
  and is not reported as successful cleanup.

## Test and acceptance boundary

Fault injection uses temporary SQLite databases, synthetic keys and envelopes,
fake Win32 boundaries, disposable child processes, and isolated test
directories. It covers process-tree divergence, timeout/cancel, Job cleanup,
post-resume identity drift, signer and database failures, restart recovery,
replay, pipe truncation/deadline/stop, dependency absence, proof/policy drift,
and missing/mismatched scope.

The final B Production Host suite passed 126/126 tests, and the 44-test core
security regression suite passed 44/44. The full B Python suite ran 695 tests and
reported 7 failures, 7 errors, and 5 skips; each failing and errored test name
matches the clean A2 baseline (662 tests, 7 failures, 7 errors, 5 skips). Client
Integration also reproduces exactly the A2 baseline's 13 failures and 4 errors.
These cross-module suites are not reported as all-pass. Raw commands, complete
output, exit code, Python version, and source commit are preserved. The focused
passing results remain `SYNTHETIC_PASS`; no synthetic result qualifies as
`REAL_VERIFIED` OS isolation.

## Remaining deployment prerequisites

Production READY still requires an independent Host service identity, separate
Executor identity and token, real AppContainer profile and filesystem grants,
enforced network boundary, deployed signed/pinned policy, actual external
replay anchor, and service deployment evidence. This task creates or changes
none of those machine-level resources.
