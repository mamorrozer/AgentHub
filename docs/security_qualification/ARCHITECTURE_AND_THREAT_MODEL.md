# AGENTHUB-V05-A: Production Host Security Architecture & Threat Model

- **Baseline Commit**: `c74ffc13c40a6972255ceee80488d8fbecc3c69f` (`feat/v05-production-host-closure-20261210`)
- **Hardening Branch**: `feat/v05-security-qualification-hardening`
- **Status Summary**:
  - `IMPLEMENTED`: Hardened `agenthub_host/security_policy.py`, `agenthub_host/canaries.py`, `agenthub_host/protocol.py` (canary qualification), and deterministic test suites.
  - `SYNTHETIC_PASS`: 88/88 production host & security qualification tests + 44/44 core security regression tests pass using real disposable Windows CNG P-256 keys, real subprocess negative tests, and simulated AppContainer isolation controls.
  - `REAL_VERIFIED`: Windows CNG P-256 non-exportable signing/verification, `LoopbackCanaryListener` host positive control, and un-isolated subprocess escape detection.
  - `BLOCKED`: Full Production Host `READY` admission (`AgentHubProductionHost` service, independent executor Windows account/token, preprovisioned AppContainer profile, and live OS-enforced AppContainer canary execution are not deployed on this host).
  - `NOT_RUN`: Live AppContainer positive/negative OS-enforced canary execution under a real independent executor account and SCM service context.

---

## 1. Security Architecture & Trust Boundaries

1. **Default-Deny Admission (`CanaryQualificationGate`)**:
   - Production execution remains `BLOCKED` unless all live deployment prerequisites (`host_sid != executor_sid`, `appcontainer_sid`, `service_name`) AND a cryptographically verified `agenthub.production-canary-qualification/2` proof bound to the exact `DeploymentSecurityPolicy` and `VerificationScope` are present and within their bounded TTL.
2. **Evidence Tier Separation (`REAL_OS_VERIFIED` vs `SYNTHETIC_TEST`)**:
   - `CANARY_QUALIFICATION_SCHEMA = "agenthub.production-canary-qualification/2"` with `operation = "canary-qualification"`, `evidence_tier = "REAL_OS_VERIFIED"`, and `test_only = False` is the **only** schema accepted by `verify_canary_qualification()` and `CanaryQualificationGate`.
   - `SYNTHETIC_CANARY_QUALIFICATION_SCHEMA = "agenthub.synthetic-canary-qualification/2"` with `operation = "canary-qualification-synthetic"`, `evidence_tier = "SYNTHETIC_TEST"`, and `test_only = True` is signed for synthetic/CI verification and validated by `verify_synthetic_canary_qualification()`, but is **unconditionally rejected** (`CANARY_SYNTHETIC_NOT_PRODUCTION`) by any production verifier.
   - Legacy v1 (`agenthub.production-canary-qualification/1`) is unconditionally rejected (`CANARY_LEGACY_SCHEMA_REJECTED`).
3. **Explicit Verdict Taxonomy (`ProbeVerdict`)**:
   - `VERIFIED` / `OS_POLICY_DENIED` / `POSITIVE_VERIFIED`: Explicit OS policy denial (`ERROR_ACCESS_DENIED` 5 / `ERROR_CANT_ACCESS_FILE` 1920 for file; `WSAEACCES` 10013 / `ERROR_ACCESS_DENIED` 5 for network) corroborated by host-side positive and negative controls.
   - `ESCAPE_DETECTED`: Probe succeeded, bytes transferred > 0, forbidden target modified, forbidden sibling created, or host loopback listener observed child connection/bytes.
   - `ENV_ANOMALY`: Target missing (`ERROR_FILE_NOT_FOUND` 2, `ERROR_PATH_NOT_FOUND` 3), host positive control unreachable, or positive workspace read/write failed.
   - `INSUFFICIENT_EVIDENCE`: Non-policy network errors (`WSAECONNREFUSED` 10061, `WSAETIMEDOUT` 10060, `WSAENETUNREACH` 10051, `WSAEHOSTUNREACH` 10065), missing host observations, or missing probe attempts.
   - `CONTRADICTORY_EVIDENCE`: Probe boolean claims contradict OS `winerror` codes, type invariants (e.g., `bool` instead of `int` for byte counts), or host disk digests.
4. **Policy & Scope Binding (`DeploymentSecurityPolicy` & `VerificationScope`)**:
   - `DeploymentSecurityPolicy` pins `host_instance`, `host_sid`, `executor_sid`, `service_name`, `profile_name`, `appcontainer_sid`, disjoint `workspace_roots` and `forbidden_canary_roots`, `allowed_executable_sha256s`, `pinned_host_key_fingerprints`, `WINDOWS_APPCONTAINER_ZERO_CAP`, `allowed_capabilities = ()`, `max_integrity_rid <= 0x1000`, `network_egress_policy = "DENY_ALL"`, and `max_canary_ttl_seconds` in `[60, 86400]`.
   - Any policy drift changes `security_policy_sha256` and invalidates prior canary proofs (`CANARY_POLICY_MISMATCH`).

---

## 2. Threat Model & Mitigations

| Threat / Attack Vector | Baseline Gap | Hardened Mitigation |
|---|---|---|
| **Network error spoofing (closed port / timeout)** | `build_network_canary_probe` treated any `OSError` (including `WSAECONNREFUSED` 10061 or `WSAETIMEDOUT` 10060) as `blocked=True`. | `LoopbackCanaryListener` proves loopback port is live (`verify_host_positive_control`); `classify_network_denial` accepts ONLY `10013`/`5` as `OS_POLICY_DENIED`; `10061`/`10060`/`10051`/`10065` yield `INSUFFICIENT_EVIDENCE`. |
| **Lying / self-reporting file canary probe** | `evaluate_file_canary_result` trusted `workspace_sha256` reported by child stdout without reading disk or testing positive read. | Host pre-seeds random positive read fixture, generates random per-run write payload, independently hashes disk output (`host_observed_workspace_sha256`), and verifies `forbidden_sibling_absent` without child self-deletion. |
| **Path overlap / traversal** | `workspace_dir` and `forbidden_path` could overlap or contain `..` in `marker_name`. | `normalize_windows_path`, `paths_overlap`, and `_validate_single_segment_name` reject overlaps (`CANARY_PATH_CONTAINMENT_INVALID`) and traversal segments. |
| **Synthetic-to-production proof confusion** | No schema/tier distinction between synthetic test proofs and real OS proofs. | Separate `CANARY_QUALIFICATION_SCHEMA` (`/2`) vs `SYNTHETIC_CANARY_QUALIFICATION_SCHEMA` (`/2`), separate CNG signing operations, and `test_only=False` + `evidence_tier='REAL_OS_VERIFIED'` enforcement. |
| **Policy drift / unpinned host key** | Canary proof bound only 5 deployment identity fields; any key in `TrustCatalogue` could sign. | `DeploymentSecurityPolicy` binds `security_policy_sha256`, `VerificationScope`, and `pinned_host_key_fingerprints` (`CANARY_SIGNER_NOT_PINNED_IN_POLICY`). |
| **Outer-envelope lifetime inflation** | `verify_canary_qualification` checked payload `expires - issued <= MAX_CANARY_LIFETIME` without bounding outer envelope duration to policy TTL. | Both payload and outer envelope durations are bounded by `min(MAX_CANARY_LIFETIME, policy_binding['max_canary_ttl_seconds'])`. |
