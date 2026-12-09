# AgentHub v0.5 Real Provider Gap Closure & Verification Plan

Baseline: `67f6fe11315812b96a676fc81032583ec70ae683` (`final8` frozen; untouched).

## 1. Five Gaps Closed vs `final8`

1. **Local Owner KeyProvider (`agenthub_workers/key_provider.py`)**
   - Added `WindowsDpapiKeyProvider` (Win32 `CryptProtectData` / `CryptUnprotectData` bound to role + `host_instance_id` entropy) and `PosixLocalKeyProvider` (`0600` local owner sealing).
   - Retained `ExternalProductionKeyProvider` as strictly fail-closed (`PRODUCTION_KEY_PROVIDER_ABSENT`) for `REAL_LOW_PRIVILEGE`.
2. **Owner-Provisioned Host Trust (`agenthub_workers/host_trust.py`)**
   - Added `<data_root>/config/host_trust.json` manifest + DPAPI-sealed Ed25519 host/authority keypairs provisioned only from a local TTY with explicit `LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX` acknowledgement.
3. **Host Broker `LOCAL_TRUSTED_OWNER` Mode (`launch_broker`, `broker_bridge.py`, `broker_port.py`, `l01/bridge.py`)**
   - Enabled `test_only=False` execution under `LOCAL_TRUSTED_OWNER` using Windows Job Objects / POSIX process groups (`isolation_claim="LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX"`), with `cancel` returning `tree_empty` and `OutOfProcessHostBrokerBridge` support.
   - Kept `REAL_LOW_PRIVILEGE` strictly blocked on `PRODUCTION_KEY_PROVIDER_ABSENT` in `IsolationPolicy`.
4. **Provider Discovery, Pinning, Auth & Lifecycle (`antigravity`, `agenthub_ext`, `codex_bridge.py`, `personal/core.py`, `base.py`)**
   - Added `<data_root>/config/providers.local.json` (`provider_config.py`) for local binary/pin/auth overrides without mutating tracked repo configs.
   - Fixed native `codex.exe` discovery (nested & hoisted `@openai/codex-win32-x64`), `api_key` auth mode, non-zero exit error classification (`RATE_LIMITED`, `QUOTA_EXHAUSTED`, `UNAUTHENTICATED`, `ACCOUNT_ELIGIBILITY_DENIED`, `MODEL_UNAVAILABLE`), `codex_bridge` artifact list unwrapping, PID-reuse-safe Win32 process tree cleanup, `TIMEOUT` (`tree_empty=True`) vs `CANCELLED` propagation, and `agy.exe` ancestor lookup.
5. **Operator Setup Wizard (`agenthub_workers/provider_cli.py`, `provider-setup.cmd`)**
   - Added `doctor`, `trust init`, `pin-sync`, `verify-plan`, and `verify-run` (`max_launches=1`, `retry=FORBIDDEN`, `--confirm-live-budget`, TTY-gated).

## 2. Verification Status Distinction

| Category | Status | Scope & Evidence |
| :--- | :--- | :--- |
| Offline Synthetic Integration (`tests/test_v05_real_provider_runtime.py`) | **Verified** | DPAPI key seal/unseal/tamper refusal, Host Trust gate, out-of-process broker, `provider_cli` wizard, hoisted/nested `codex.exe` discovery, full Antigravity & Codex lifecycles (success, cancel + grandchild tree termination, timeout, error classification, quota settlement) |
| Read-only Local Host Toolchain (`provider_cli doctor --json`) | **Verified (Read-Only)** | Observed local Windows Job / Restricted Token capabilities, `agy.exe` & `codex.exe` discovery, pin status, and `codex login status` without modifying credentials or calling vendor APIs |
| Live Gemini (`antigravity-cli`) Execution | **UNVERIFIED (NOT_RUN)** | No live external vendor API call made in this task; requires operator-authorized 1-launch `verify-run` |
| Live Codex (`codex`) Execution | **UNVERIFIED (NOT_RUN)** | No live external vendor API call made in this task; requires operator-authorized 1-launch `verify-run` |
| `REAL_LOW_PRIVILEGE` Multi-Principal Sandbox | **BLOCKED (`PRODUCTION_KEY_PROVIDER_ABSENT`)** | Intentionally fail-closed until an external KMS/HSM and OS low-privilege sandbox principal are integrated |

## 3. Minimal-Budget Live Verification Runbook (Operator)

1. Run `provider-setup.cmd doctor --json` and confirm `antigravity-cli` / `codex` executables are detected.
2. Run `provider-setup.cmd trust init --profile local-owner --yes-ack LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX`.
3. Run `provider-setup.cmd pin-sync --provider all`.
4. Generate an isolated synthetic verification project with `provider-setup.cmd verify-plan --provider <provider> --model <model> --work <abs-dir> --json`.
5. Grant exactly 1 launch in TTY via `agenthub-admin.cmd grant`, update `<abs-dir>/.agenthub_personal/worker_policy.json` if testing `codex`, and run `provider-setup.cmd verify-run ... --confirm-live-budget --json`.

## 4. Remaining External / Production Blockers

1. **Live Vendor Verification (`UNVERIFIED`)**: Bounded 1-launch runs against real Gemini and Codex endpoints with operator-approved budget and active account eligibility.
2. **Production Multi-Principal Isolation (`BLOCKED`)**: `REAL_LOW_PRIVILEGE` requires an external KMS/HSM (`ExternalProductionKeyProvider`) plus OS-level low-privilege principal & filesystem/network boundary enforcement.
3. **Release / Licensing (`publishable=false`)**: License and release-packaging sign-off remain outside v0.5 runtime enablement.
