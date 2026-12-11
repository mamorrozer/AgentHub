# AGENTHUB-V05-A / A2: Production Host Security Architecture & Threat Model

- **Baseline Commit**: `c74ffc13c40a6972255ceee80488d8fbecc3c69f` (`feat/v05-production-host-closure-20261210`)
- **Hardening Branch**: `feat/v05-security-qualification-hardening`
- **Preserved A1 Commits**: `dece0b6567be483f20a0210df6a1da1ea0a79f6d`, `670a5470367b5e6b8c59bd78c19ecdb7bc6b3517`
- **A2 Code Commit**: `7d1a1ae384d113f632382e9d4ce161b6c812c62c`
- **Status Summary**:
  - `IMPLEMENTED`: Hardened `agenthub_host/security_policy.py`, `agenthub_host/canaries.py`, `agenthub_host/protocol.py`, and deterministic A2 counterexample & regression tests.
  - `SYNTHETIC_PASS`: 93/93 production host & security qualification tests + 44/44 core security regression tests pass.
  - `REAL_VERIFIED`: Windows CNG P-256 non-exportable signing/verification, `LoopbackCanaryListener` host positive control, un-isolated subprocess file/network escape detection, and `python -B -m agenthub_host doctor` fail-closed `BLOCKED` (exit 2).
  - `BLOCKED`: Production `READY` admission (`AgentHubProductionHost` SCM service, independent executor Windows account/token, and preprovisioned AppContainer profile are not deployed on this host).
  - `NOT_RUN`: Live OS-enforced AppContainer canary execution under a real independent executor account and SCM service context.

---

## 1. Security Architecture & Trust Boundaries

1. **Zero-Bypass Live Prerequisite Enforcement (`CanaryQualificationGate.evaluate`)**:
   - `require_live_prerequisites=False` is unconditionally rejected (`LIVE_PREREQUISITES_BYPASS_FORBIDDEN`).
   - Caller-supplied identity strings (`live_host_sid`, `live_executor_sid`, `live_appcontainer_sid`) are unconditionally rejected (`UNTRUSTED_CONFIG_IDENTITY_REJECTED`) so configuration values can never impersonate OS measurements.
   - `CanaryQualificationGate.evaluate()` directly invokes `measure_current_process()`, `measure_token(executor_token_handle)`, and `derive_appcontainer_sid(profile_name)` and verifies `PRIMARY` token types, non-elevation, Low/Medium integrity limits, and strict `host_sid != executor_sid`.
   - Synthetic test verification is isolated in `CanaryQualificationGate.evaluate_synthetic()`, which **never** returns `production_eligible=True` or `ready_for_production=True`.
2. **Evidence Source & Provenance Boundary (`REAL_OS_VERIFIED` vs `SYNTHETIC_TEST`)**:
   - Direct raw-dict `sign_canary_qualification(...)` is blocked (`REAL_QUALIFICATION_REQUIRES_LIVE_OS_QUALIFIER`).
   - Only `IsolationCanaryQualifier.qualify()` running over the real `WindowsIsolationBackend` (`type(backend) is WindowsIsolationBackend`), real `_SuspendedControl`, live Windows token/process measurements, live `LoopbackCanaryListener`, and host-side disk verification can invoke internal `_sign_live_os_canary_qualification(...)`.
   - `execution_provenance` (`agenthub.canary-execution-provenance/1`) binds `qualifier_mode == "LIVE_WINDOWS_APPCONTAINER"`, `backend_id == "windows-appcontainer"`, `WINDOWS_PROCESS_TOKEN` / `WINDOWS_TOKEN_HANDLE` measurement sources, distinct `host_pid != child_pid`, distinct `host_creation_ticks != child_creation_ticks`, `loopback_listener_verified == True`, and `host_disk_verified == True`.
   - Synthetic tests must use `sign_synthetic_canary_qualification(...)` or `IsolationCanaryQualifier.qualify_synthetic(...)`, which emit `SYNTHETIC_TEST` (`test_only=True`, `qualifier_mode="SYNTHETIC_TEST_HARNESS"`) and are unconditionally rejected by `verify_canary_qualification()` and `CanaryQualificationGate.evaluate()`.
3. **Mandatory 9-Field `VerificationScope` (`expected_scope` Required)**:
   - `expected_scope=None` fails closed (`CANARY_SCOPE_REQUIRED`) in both `verify_canary_qualification()` and `CanaryQualificationGate.evaluate()`.
   - `VerificationScope.compare()` strictly checks all 9 fields: `workspace_root_sha256`, `forbidden_root_sha256`, `forbidden_target_path_sha256`, `probe_executable_sha256`, `loopback_target`, `external_target`, `udp_target`, `os_platform`, and `probe_protocol_version`.

---

## 2. Host Key Protection Boundary

- **OS & CNG KSP Boundary**: Host CNG keys (`KeyPurpose.HOST`) are persisted non-exportably (`Export Policy = 0`, `Key Usage = 2`) in the Windows Software Key Storage Provider under the dedicated Host service account. Any process running under the same Windows user as the Host key can call `NCryptSignHash`; therefore:
  1. **CNG signature validity != real OS isolation evidence**: A valid Host CNG signature proves only that a process with access to the Host KSP key signed the envelope—it does **not** prove the payload came from real OS isolation.
  2. **Authorized production signing components**: Only the dedicated Production Host service process (running as the pinned `host_sid` SCM service account, isolated from untrusted workers and test harnesses) may hold `KeyPurpose.HOST` signing access, and within software only `IsolationCanaryQualifier.qualify()` (after live OS measurements and `WindowsIsolationBackend` execution) is permitted to sign `canary-qualification`.
  3. **Python type tags are not a security boundary**: Checks like `isinstance(control, _SuspendedControl)` and `type(backend) is WindowsIsolationBackend` prevent accidental misuse/mocking in-process, but the cryptographic/OS trust boundary relies on separate Windows service/executor accounts, pinned `TrustCatalogue` + `pinned_host_key_fingerprints`, and fail-closed verification against live OS measurements.
