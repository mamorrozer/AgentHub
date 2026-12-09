# AgentHub v0.5 Real Provider Deployment Guide

This guide covers configuring and validating real **Gemini (`antigravity-cli`)** and **Codex (`codex`)** workers on a local owner-operated workstation using the `LOCAL_TRUSTED_OWNER` trust profile.

## 1. Prerequisites (Configured by Operator)

Before running AgentHub real workers, ensure the following external items are present on the machine:

### Common
- **Python 3.12+** with local dependencies installed via `install.cmd`.
- **Dedicated Data Root** outside the repository (`wizard.cmd --data-root <abs-path>` or `AGENTHUB_DATA_DIR`).
- **Interactive Local Terminal (TTY)**: Host Trust provisioning (`trust init`), binary pin sync (`pin-sync`), and budget grants (`agenthub-admin.cmd grant`) require a real local TTY.

### Gemini (`antigravity-cli`)
1. Install standalone `agy.exe` (for example under `<workspace-parent>/tools/agy/bin/agy.exe`, `%LOCALAPPDATA%\agy\bin\agy.exe`, on `PATH`, or pointed to by `AGENTHUB_AGY_EXE`).
2. Ensure the local Antigravity CLI account is signed in and eligible for the target model (`gemini-4-hydrogen-medium`, `gemini-4-neon-medium`, `gemini-4-neon-high`, `gemini-4-carbon-medium`).
3. Verify the local binary hash matches the pin (`pin-sync --provider antigravity-cli` writes the measured SHA-256 to `<data_root>/config/providers.local.json`).

### Codex (`codex`)
1. Install `@openai/codex` (including the native `@openai/codex-win32-x64` binary) so `codex.exe` is discoverable via `npm` or `PATH`.
2. Authenticate locally using **one** of:
   - `codex login` (ChatGPT OAuth, `auth_mode="chatgpt_oauth"`), or
   - `OPENAI_API_KEY` (`auth_mode="api_key"`).
3. In the target project's `<project>/.agenthub_personal/worker_policy.json`, explicitly opt in:
   - `"enabled": true`
   - `"subscription_status": "available"`
   - `"auth_mode": "chatgpt_oauth"` (or `"api_key"`)
4. Sync the local binary SHA-256 pin (`pin-sync --provider codex`).

## 2. Quick Operator Setup Wizard

Run these commands from an interactive local terminal in the AgentHub root:

```bat
:: 1. Read-only environment & toolchain check
provider-setup.cmd doctor --project "<abs-project-path>" --json

:: 2. Provision owner-sealed Host Trust (DPAPI on Windows, 0600 local key on POSIX)
provider-setup.cmd trust init --profile local-owner --yes-ack LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX

:: 3. Pin local antigravity-cli and codex binaries into <data_root>\config\providers.local.json
provider-setup.cmd pin-sync --provider all

:: 4. Grant bounded execution budget (example: 1 launch)
agenthub-admin.cmd grant --project "<abs-project-path>" --client antigravity --bucket execute --amount 1
agenthub-admin.cmd grant --project "<abs-project-path>" --client codex --bucket execute --amount 1
```

## 3. Minimal-Budget Live Verification

Use `verify-plan` (read-only) to generate a single-launch verification runbook, then `verify-run` (interactive TTY + explicit `--confirm-live-budget`) to run **at most 1 launch** (`retry: FORBIDDEN`) in an isolated synthetic project:

```bat
provider-setup.cmd verify-plan --provider codex --model gpt-6.1-sol --work "<abs-verify-dir>" --json
provider-setup.cmd verify-run --provider codex --model gpt-6.1-sol --work "<abs-verify-dir>" --confirm-live-budget --json
```

## 4. Security & Isolation Boundaries

| Profile / Mode | Key Protection | Process Isolation | Security Claim | Status |
| :--- | :--- | :--- | :--- | :--- |
| `LOCAL_TRUSTED_OWNER` | Win32 DPAPI (`CryptProtectData` with role + `host_instance_id` entropy) or POSIX `0600` local key | Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, active process limit) or POSIX process group | `LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX` (lifecycle & tree termination; **NOT** a filesystem/network security sandbox) | **Implemented** |
| `REAL_LOW_PRIVILEGE` | Requires approved external KMS/HSM (`ExternalProductionKeyProvider`) | Dedicated OS low-privilege principal + verified FS/network boundary | Full multi-principal sandbox | **Fail-closed (`PRODUCTION_KEY_PROVIDER_ABSENT`)** |

## 5. Troubleshooting

- `HOST_TRUST_NOT_PROVISIONED`: Run `provider-setup.cmd trust init --profile local-owner --yes-ack LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX` in a local TTY.
- `AGY_CLI_SHA_MISMATCH` / `UNPINNED`: Run `provider-setup.cmd pin-sync --provider all` after inspecting `doctor --json`.
- `CODEX_CAPABILITY_SNAPSHOT_STALE` / `CODEX_SUBSCRIPTION_UNKNOWN`: Confirm `codex login status` succeeds, set `enabled: true` and `subscription_status: "available"` in `<project>/.agenthub_personal/worker_policy.json`, and ensure `auth_mode` matches.
- `BUDGET_ZERO`: Grant explicit launches via `agenthub-admin.cmd grant` in a local TTY.
