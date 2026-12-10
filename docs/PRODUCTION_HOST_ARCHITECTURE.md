# Production Host execution boundary

Status: IMPLEMENTATION_PARTIAL / PRODUCTION_BLOCKED. Baseline:
`acdcb0f509cfce6b50aec0bc6283d245e3a46917`. This delivery is separate from
v0.5 R1, the Provider Adapter work, and historical synthetic acceptance.

## Decision and threat model

Treat the Worker as hostile code. The Authority authorizes a bounded request;
the Host measures the actual launch. They have different non-exportable keys.
The Host must run as a dedicated SCM service, and the executor must have a
different measured TokenUser SID plus an OS-enforced file/network boundary.
An administrator or a compromised kernel is outside the software-KSP threat
model. A claimed username, configuration boolean, process ID, signature alone,
or Job Object is insufficient evidence of isolation.

Three Windows approaches were considered:

* Restricted Token: useful privilege/SID reduction; usually retains TokenUser.
  Does not create a general network boundary or a workspace-only file policy.
* Dedicated account + manually maintained ACL/WFP rules: independent SID, but
  ACL inheritance, shared groups, loopback, brokers and firewall exceptions need
  independent verification. Not safe to infer from account existence.
* Dedicated account + preprovisioned AppContainer + Job: recommended local
  design. AppContainer supplies capability-based file/network access; Job
  supplies suspended-start assignment, timeout and kill-on-close. Integration
  and real negative tests are still required. This delivery implements native
  suspended AppContainer preparation with atomic Job association. The complete
  dedicated-account path is NOT_RUN, and resume remains blocked because live
  file/network canary qualification is not implemented.

For incompatible provider CLIs use a dedicated Hyper-V VM with an immutable
image, no shared user profile/host paths, a brokered artifact directory and an
egress proxy with destination allowlists. A VM also needs real boundary tests;
the existence of Hyper-V is not evidence of correct isolation.

## Modules and trust flow

`agenthub_host.keys` owns CNG ECDSA P-256 handles; no private-byte export API.
Only explicit provisioning creates a key. Open fails when a key is lost.
Authority and Host purpose, public fingerprint, validity, revocation and signing
domain are checked. Versioned production envelopes cannot be confused with
the vendored TEST_ONLY Ed25519 artifacts. Only public records cross identities.

`agenthub_host.protocol` recomputes the complete launch-request digest and
validates signed Grant bindings, lifetime, host instance, host/executor SID and
deployment policy digest. Grant issuance remains an Authority responsibility;
this component never substitutes for existing TTY/epoch/quota authorization.

`agenthub_host.state` burns a Grant and nonce transactionally before any spawn.
Request contents, prompts, credentials and private keys are not journaled. The
SQLite journal records digests, status transitions and measured facts. A crash
after consumption yields UNKNOWN, never automatic re-execution. Hash chains
support inspection, but require externally retained anchors and deployment
ACLs to resist offline rollback. Deleting/restoring this DB is not recovery.

`agenthub_host.windows` measures native tokens, SCM state and Job capability.
It implements two-phase suspended preparation using a caller-supplied dedicated
primary token, zero network capabilities, no inherited handles, executable hash
pinning, atomic Job membership and actual child-token measurement. It does not
create accounts, profiles, ACLs, firewall rules or services. Derived AppContainer
SID alone does not prove a profile exists. Resume validates a durable, signed
Host permit and still refuses absent canary qualification; there is no bypass.

`agenthub_host.service` implements native SCM callbacks and protected-config
startup checks. Console invocation is rejected by the actual dispatcher. It
does not install a service or expose an unauthenticated launch endpoint. Current
blocked startup reports STOPPED/1066 instead of RUNNING. See
`PRODUCTION_HOST_SERVICE.md` for exact manual deployment and test boundaries.

`agenthub_host.broker` exposes doctor/prepare/start/poll/cancel/reconcile/cleanup
without altering `agenthub_workers/broker_port.py`. Both the baseline preview
port and the unqualified native isolation backend keep real execution blocked.
There is no fallback to PersonalLocalHostBroker or TEST_ONLY execution.

## Lifecycle invariants

Before start: reverify signature, expiry, revocation, request/policy bindings and
actual service/token identities. Consume durably, create suspended, assign Job,
measure child token and creation time, persist a signed pre-resume permit, then
resume and persist the actual signed Launch Fact. A production backend must
enforce this ordering and expose no mutable
fixture path. Output and IPC handles must be explicitly allowlisted; workers
must never inherit service, key, token or Job handles.

After start: timeout/cancel terminate the entire Job and verify it is empty.
Do not reuse bare PIDs after restart. Reconcile requires creation-time and
identity matching; uncertain entries retain their consumed Grant. Cleanup must
preserve signed launch/outcome facts and the replay journal. Signing or journal
failure before resume kills the suspended process; failure after resume is an
uncertain execution, not NOT_STARTED or a refundable automatic retry.

These lifecycle rules include requirements still missing from the integration;
this delivery has not launched an isolated worker. Signed resume-permit negative
tests are not production Host Launch Facts. Authenticated dispatch, live canary
qualification, actual resume/outcome integration and end-to-end lifecycle
recovery need implementation and deployed tests. Production Host Launch Facts
and SCM crash/restart remain NOT_RUN. The OS supports relevant primitives; a
missing independent token/profile or incomplete software must not be described
as Windows lacking AppContainer support.

## Official platform references

* [CNG key creation](https://learn.microsoft.com/en-us/windows/win32/api/ncrypt/nf-ncrypt-ncryptcreatepersistedkey)
* [Key properties and export policy](https://learn.microsoft.com/en-us/windows/win32/seccng/key-storage-property-identifiers)
* [Token measurements](https://learn.microsoft.com/en-us/windows/win32/api/securitybaseapi/nf-securitybaseapi-gettokeninformation)
* [Restricted Tokens](https://learn.microsoft.com/en-us/windows/win32/secauthz/restricted-tokens)
* [AppContainer isolation](https://learn.microsoft.com/en-us/windows/win32/secauthz/appcontainer-isolation)
* [AppContainer launch](https://learn.microsoft.com/en-us/windows/win32/secauthz/implementing-an-appcontainer)
* [Job Objects, including WMI exception](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)
* [Service failure actions](https://learn.microsoft.com/en-us/windows/win32/api/winsvc/ns-winsvc-service_failure_actionsa)

Job kill-on-close takes effect when the last Job handle closes. Job membership
alone cannot prevent WMI/service-mediated creation or other broker escapes.
