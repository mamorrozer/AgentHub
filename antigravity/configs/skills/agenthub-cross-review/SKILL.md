---
name: agenthub-cross-review
description: >-
  Use after implementing or modifying critical modules to trigger a bounded,
  fail-closed cross-model code review via AgentHub MCP (`ah_authorize_check`,
  `ah_review_git_diff`, `ah_read_review_report`) or `provider-setup.cmd
  --from-git-diff`.
---

# AgentHub Cross-Model Review Skill

Use this skill when you finish editing a critical module and want an independent
cross-model review (for example, Gemini implementing and Claude reviewing, or
vice versa) without manually listing `--input` files.

## Guardrails

- **Never bypass owner authorization**: If `ah_authorize_check` or
  `ah_review_git_diff` returns `authorized: false` or `status: "BLOCKED"`,
  **stop immediately**, present the exact `owner_action_command` to the user,
  and wait for the local owner to authorize the project (or add a `trust-root`
  via `provider-setup.cmd trust-root add <DIR>`) in an interactive terminal.
- **No secret staging**: Sensitive files (`.env`, `credentials.json`, keys,
  tokens) are automatically refused. Do not force-stage them.
- **Bounded scope**: Let `ah_review_git_diff` (or `--from-git-diff`) auto-discover
  changed files and local `#include` / `import` header dependencies within
  `max_files` / `max_total_bytes` limits.

## Standard 4-Step MCP Workflow

1. **Preflight authorization check (0 model requests)**:
   Call `ah_authorize_check` with:
   - `project`: `<PROJECT_DIR>`
   - `provider`: `"antigravity-cli"` (or `"codex"`)
   - `model`: `"claude-sonnet-5-5-medium"` (or another catalog review model)
   If `authorized` is `false`, stop and ask the owner to run `owner_action_command`.

2. **Run cross-model git-diff review**:
   Call `ah_review_git_diff` with:
   - `project`: `<PROJECT_DIR>`
   - `provider`: `"antigravity-cli"`
   - `model`: `"claude-sonnet-5-5-medium"`
   - `review_artifact`: `"outputs/review_report.md"`
   - Optional: `base_ref` (omit for auto working-tree or `HEAD~1..HEAD`), `focus`, `extra_inputs`, `dry_run: true` to preview context first.

3. **Read structured review report**:
   Call `ah_read_review_report` with:
   - `project`: `<PROJECT_DIR>`
   - `report_path`: `"outputs/review_report.md"`

4. **Apply valid fixes & verify**:
   Address valid High/Medium findings locally, then re-run deterministic tests
   before concluding.

## CLI Fallback (`--from-git-diff`)

When MCP is unavailable, run from `<AGENTHUB_ROOT>`:

```powershell
.\provider-setup.cmd run `
  --project "<PROJECT_DIR>" `
  --provider antigravity-cli `
  --model claude-sonnet-5-5-medium `
  --from-git-diff `
  --expected-artifact outputs/review_report.md `
  --prompt "Use ONLY built-in read_file and write_to_file. Do NOT call any mcp_* tools, search tools, or run_command. Review the staged git diff files and headers, and write High/Medium/Low findings to outputs/review_report.md." `
  --yes --json
```
