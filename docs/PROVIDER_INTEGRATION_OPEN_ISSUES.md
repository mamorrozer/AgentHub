# Open Issues & Production Blockers

1. **Production Host Broker Not Deployed (`PRODUCTION_HOST_BROKER_ABSENT`)**
   - `AgentHubProductionHost` SCM service, CNG P-256 non-exportable keys, independent Executor SID/AppContainer profile, file/network canary qualification, and authenticated Host IPC are not deployed on this machine (`codex/agenthub-v05-production-host` remains `PRODUCTION_BLOCKED`).
   - `l01/bridge.py` and `agenthub_workers/broker_port.py` intentionally fail closed until a real Production Host Broker provides a verified `agenthub.production-host-doctor/1` READY proof.

2. **Real Windows TTY Approval Not Executed (`NOT_RUN`)**
   - Unattended approval is forbidden. Production E2E requires an interactive Windows terminal confirmation by the owner against the deployed installation.

3. **Online Budgets & Codex Opt-In Remain Closed (`BUDGET_ZERO` / `GLOBAL_CLIENT_FORBIDDEN`)**
   - Online default budgets remain `0` and Codex remains explicit-only (`config/authority_policy.json`, `personal/quota.py`) until explicitly authorized by the owner.

4. **`agy.exe` Binary Pin Drift (`1.5.21` -> `1.5.27`)**
   - Bundled configs (`client_integration/configs/clients.json`, `antigravity/configs/antigravity.json`) pin `agy.exe` `1.5.21` (`937CB9AE141B4FF2E0488BBDFE348E534728F5A16FFF3241B162B6D23A4C74E4`), whereas the local tool binary is `1.5.27` (`D9ED57CA40F41B2DF6B063C47691C0BAD0957F95B1CD8C633BE6E463E90F6CD4`, Authenticode Valid `CN=Google LLC`).
   - Pin verification was kept strict (fail-closed) and bundled pins were left untouched; an explicit owner decision is required to update the pin to `1.5.27` when ready.

5. **Codex Subscription & Model Availability Unverified (`UNKNOWN`)**
   - `codex login status` reports `Logged in using ChatGPT`, which does not prove model availability or subscription quota; `config/model_resources.json` remains `UNVERIFIED` / `UNKNOWN` / `NOT_RUN`.
