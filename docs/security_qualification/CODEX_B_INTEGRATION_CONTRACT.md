# B-to-A2 Production Host Integration Contract

**Consumer branch:** `feat/v05-host-lifecycle-hardening`
**A2 interface baseline:** `cc9a9c8d915bc56eb1cfbae1439fee31a5621575`
**Status:** implemented at the B-owned Host boundary; trusted deployment composition remains `BLOCKED`.

This contract records the interface expected from the coordinator-owned security
qualification layer and its deployment composition root. B consumes the A2
qualification implementation without editing `canaries.py`, `security_policy.py`,
or `protocol.py`.

## Trust inputs and admission

The reviewed deployment composition root must load policy, scope, trust catalogues,
deployment, canary proof, and executable pins from independently pinned sources.
The exact `DeploymentSecurityPolicy` and `VerificationScope` objects passed to
`ConfiguredRuntime` must match the deployment and remain fixed for the lifetime of
the service instance. Broker `doctor()` and each launch re-evaluate the A2
`CanaryQualificationGate`; only `REAL_OS_VERIFIED` is eligible. The Host key
fingerprint must be valid for the Host purpose, current in the caller-pinned Host
`TrustCatalogue`, and listed in the pinned policy. Prepare fixes the complete
canary proof digest; start must receive and validate the same digest, policy,
scope, signer, and expiry.

No value returned by Broker Doctor is itself a trust root. L01 must call
`verify_production_broker_ready()` with caller-pinned `trust_catalogue`,
`deployment`, `security_policy`, `expected_scope`, and a fresh caller-generated
`expected_nonce`. The same independent pins must be carried through
`HostLaunchBrokerPort` and L01's `bridge.doctor()` call path. Missing caller pins,
`SYNTHETIC_TEST`, self-attested policy, stale nonce, policy digest mismatch, or
scope mismatch is a fail-closed refusal. The current L01 callers do not yet plumb
all these deployment pins; this is an integration blocker, not a reason to weaken
the verifier.

## Replay anchor adapter

The service composition root may inject `RuntimeDependencies.external_replay_anchor`
only after independently pinning and authenticating the anchor service. It must
also inject a separate caller-pinned
`RuntimeDependencies.external_replay_anchor_catalogue`. Receipts are verified
under the distinct `KeyPurpose.REPLAY_ANCHOR`; a service-provided
`production_trusted` boolean is not accepted as trust evidence. The adapter
implements `ReplayAnchor` from `agenthub_host.state`:

```python
read_head(journal_id: str, challenge_nonce: str) -> signed_envelope
compare_and_append(
    journal_id: str,
    expected_sequence: int,
    expected_head: str,
    records: Sequence[tuple[int, str]],
    challenge_nonce: str,
) -> signed_envelope
```

The journal ID is the pinned `Deployment.host_instance`. B generates a fresh
cryptographic challenge nonce for every read and append call. `read_head` returns
an envelope signed with purpose `replay-anchor`, operation `replay-anchor-head`,
and payload `{schema, journal_id, sequence, head, challenge_nonce}`. The response
must echo the challenge, so a still-valid older head receipt cannot be replayed.
`compare_and_append` must be
linearizable, reject a stale expected head, append the contiguous
`(sequence, event_sha256)` records, and return the same payload shape under
operation `replay-anchor-append`. B verifies each signature against the separate
caller-pinned anchor catalogue, exact journal/sequence/head binding, and a
maximum 60-second envelope lifetime. A process-local fake, test double, SQLite
copy, Host-signed statement, or self-reported boolean cannot qualify production
readiness. The repository has no such deployed adapter or catalogue, so
production readiness remains blocked.

The host journal transaction binds one or more hash-chained records to the
external head before SQLite commits. Distributed storage cannot be made atomic by
this interface alone: if anchor append succeeds but local SQLite commit fails,
the next operation intentionally detects divergence and blocks. Operations must
stop for trusted operator reconciliation; the adapter must never roll back the
anchor or replay consumed grants from an old snapshot.

## Service composition inputs

`ConfiguredRuntime(..., dependencies=RuntimeDependencies(...))` is the injection
point. A production composition root must provide all of:

| Dependency | Contract | Missing behavior |
|---|---|---|
| `external_replay_anchor` + `external_replay_anchor_catalogue` | Independently pinned, authenticated, monotonic anchor adapter and separate signer catalogue described above. | Doctor blocks; no authorization or lifecycle write. |
| `grant_provider` | Validates an Authority-signed, one-use grant against the pinned Authority catalogue, explicit budget, project, task and expiry. | Doctor blocks; launch denied. |
| `executor_token_provider` | Supplies a dedicated, measured Executor primary token and real OS identity for each preflight. | Doctor blocks; no suspended process is resumed. |
| `executable_pin_provider` | Supplies approved executable digests and validates each launch image. | Doctor blocks; launch denied. |

The composition root must also provide the pinned deployment, Host and Authority
catalogues, policy, scope, canary proof, Host key, journal path, named pipe, and
Authority SID. It must establish the actual service identity and OS-enforced
filesystem and network boundaries outside this repository. This branch does not
provision accounts, keys, ACLs, firewall rules, services, or a production trust
root. The standalone CLI injects no trusted providers and is expected to report
`BLOCKED`.

## Host READY attestation and L01

For production admission, L01 checks a fresh Host Doctor response signed by the
pinned Host key and bound to the caller's challenge nonce and deployment. It
requires `status=READY`, `execution_mode=PRODUCTION_ISOLATED`,
`host_fact_verification=VERIFIED`, and `isolation_claim=VERIFIED_OS_ISOLATION`.
The qualification must be `REAL_OS_VERIFIED` and bind the exact
`security_policy_sha256`, Qualification ID, expected scope, Host key fingerprint,
and deployment identity. The signed response and qualification validity windows
are bounded. A `SYNTHETIC_TEST` result is never production eligible.

The current B verifier implements these requirements. L01 callers must be updated
by the integration coordinator to obtain pins from the authorized deployment
configuration and pass them explicitly. Until that wiring and trusted runtime
dependencies exist, L01 and Host Doctor remain `BLOCKED`.

## Lifecycle fact contract

The journal uses compare-and-set state transitions and records the signed fact
envelope in the same hash-chained SQLite event as its transition:

| Transition | Required durable fact |
|---|---|
| `PREPARING -> PREPARED` | signed Resume Permit |
| `STARTING -> RUNNING` | signed Launch Fact, after ResumeThread and identity remeasurement |
| `RUNNING -> SUCCEEDED/FAILED/CANCELLED/TIMEOUT` | signed Outcome Fact, after whole-Job completion/cleanup is confirmed |

Any signing, storage, process identity, or Job cleanup uncertainty terminates in
`UNKNOWN` or leaves a durable active state that restart recovery changes to
`UNKNOWN`. `UNKNOWN` cannot be retried automatically. Journal mutation requires
the exact expected prior state. An external anchor mismatch or unavailable anchor
blocks all mutations.

## Ownership and acceptance

AGY continues to own the qualification protocol and policy implementation. B owns
the broker, Windows process lifecycle, Host state journal, dispatch, service
composition boundary, Host key wrappers, and L01 verifier. The coordinator owns
plumbing independent deployment pins through the Worker/Client/L01 call graph and
providing independently operated production dependencies. No production
acceptance may be inferred from synthetic tests or from local Host READY output.
