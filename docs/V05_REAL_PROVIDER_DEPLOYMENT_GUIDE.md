# AgentHub v0.5 Local Provider Setup

This preview supports two separate execution tiers. `LOCAL_TRUSTED_OWNER` is for a personally supervised local attempt. It is not a sandbox. `REAL_LOW_PRIVILEGE` remains production-blocked until its independent identity, filesystem/network boundary and production key requirements are actually present.

## Provider status in this preview

- Gemini/Antigravity: discovered and SHA-pinned when configured; disabled by default. Real authentication and model availability are `UNVERIFIED` until a separately approved attempt.
- Codex: explicitly enabled in `client_integration/configs/clients.json`, but `real_mode=false`, `real_preflight_approved=false`, and `auto_dispatch_candidate=false`. It is not automatically routed.
- Online budget: zero by default. Offline synthetic test allowances do not authorize real calls.
- CLI credentials: the product does not call `codex login status`, inspect credential files, copy credentials, or infer authentication from a local credential store.

## Readiness checks and local pins

Install the preview using `install.cmd`; choose an explicit external data root with `wizard.cmd --client local --mode offline --data-root "<absolute-path>"`. Use `doctor.cmd --json` to inspect this installation. Provider-specific checks are read-only with respect to account state: `provider-setup.cmd doctor --json` reports authentication as `UNVERIFIED` and may report executable presence, version, SHA-256 and pin mismatch.

After reviewing the discovered executable, a local TTY operator may write its SHA-256 pin to `<data_root>/config/providers.local.json`:

```bat
provider-setup.cmd pin-sync --provider antigravity-cli
provider-setup.cmd pin-sync --provider codex
```

Pinning proves only which local executable was selected. It does not prove account eligibility, authentication, a model response, or sandboxing.

## Create a one-attempt plan

Use one new, isolated synthetic work directory per provider. The plan command creates a sample source file, one test, and a disabled worker profile; it makes no model request and grants no budget.

```bat
provider-setup.cmd verify-plan --provider antigravity-cli --model gemini-4-hydrogen-medium --work "<fresh-gemini-work>" --json
provider-setup.cmd verify-plan --provider codex --model gpt-6.1-sol --work "<fresh-codex-work>" --json
```

Review the generated `verify_plan.json` and disabled worker profile. Each provider has its own separate budget decision. Do not change `budget_approval` to `OWNER_APPROVED_SEPARATELY`, enable its profile, or set `real_preflight_approved=true` until the user has personally approved that provider's exact one-launch budget. Keep `max_launches=1` and `retry=FORBIDDEN`.

## Run after separate user approval

Only after the provider-specific budget approval, the owner may provision or verify `LOCAL_TRUSTED_OWNER` Host Trust in a real local TTY, enable the exact reviewed profile, and run:

```bat
provider-setup.cmd verify-run --provider <antigravity-cli-or-codex> --model <reviewed-model> --work "<matching-work-dir>" --confirm-live-budget --json
```

The command requires a real TTY, separately approved plan and project budget, the matching enabled profile and a personally typed attempt challenge. It allows one launch and never retries. If the attempt starts and then fails, preserve that terminal result and do not retry.

Record the verification report's requested and reported model, result/status, usage, artifact list and SHA-256, budget settlement, Host Trust and lifecycle facts. Do not treat CLI installation, a matching pin, a sign-in claim, or a synthetic test as live-provider evidence.

## Security tiers

| Tier | Enforced boundary | Claim |
|---|---|---|
| `LOCAL_TRUSTED_OWNER` | DPAPI-sealed local key on Windows, TTY confirmation, explicit project, explicit launch budget, Job Object lifecycle | Owner-supervised local execution; **not a security sandbox**; never `PRODUCTION_ISOLATED` |
| `REAL_LOW_PRIVILEGE` | Requires independent production key, execution identity, filesystem and network boundaries, Host READY attestation, complete Launch Fact checks, and production lifecycle/recovery | **BLOCKED** until every item is implemented and verified |

Do not alter Windows users, ACLs, firewall rules or services to make the production tier appear ready. See `V05_SECURITY_ACCEPTANCE.md` for current acceptance status.
