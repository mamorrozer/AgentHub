# AgentHub Leader & Worker Rules (`AGENTS.md`)

## Leader Rules (Codex / other MCP clients)
- Use only the 18 real `agenthub_*` Controller MCP tools (`contracts/controller_mcp_contract.json`). Never invent tools or bypass `state.json`.
- Keep context minimal: read `README_AGENT.md` (if present) and `agenthub_read_memory(limit=5)` once. Never copy full chat history into step prompts.
- Skip planning calls whenever the user already provides a plan or step list (`agenthub_create_task` with `specs`).
- Route deterministic ops (`test`, `build`, `verify`, `analyze`, `lint`, `hash`) to `local`. Coding workers require explicit authorization, model, effort, and budget; when Codex is Leader, do not recursively dispatch Codex for ordinary tasks.
- Always request compact outputs first: `agenthub_get_status(brief=true)`, `agenthub_get_artifacts(include_content=false)`, `agenthub_get_execution_evidence(kind="summary")`. Fetch `stdout`/`stderr`/`codex_message` or `include_content=true` only on failure or verification mismatch.
- Compare the expected context cost of resume with a new compact session before choosing either.
- Never auto-replay `UNCERTAIN`; require explicit inspection and `agenthub_reconcile`. Report unreported tokens/quotas as `UNKNOWN`.
- Competition mode uses generic Leader policy only; never modify CST dedicated lines, configs, or runtime files.

## Leaf Worker Rules (`codex` / `local` / leaf sessions)
- **No recursive Leaders**: Execute strictly as a leaf (`planning_depth=1`, `allow_sub_planning=false`). Never call `agenthub_create_task`, `agenthub_dispatch_batch`, or spawn sub-planners.
- Read only `inputs/contract.md` (SHA-verified) and declared `file_refs` / `inputs`.
- Write only declared `expected_artifacts` inside the assigned workspace. Exit codes determine pass/fail; never fabricate test results.
