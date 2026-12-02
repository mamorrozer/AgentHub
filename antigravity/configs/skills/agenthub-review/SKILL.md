---
name: agenthub-review
description: >-
  Use this skill when executing an AgentHub code review task inside an
  Antigravity worker session (Gemini or Claude) to produce structured findings
  in outputs/review.json and outputs/artifact.json under
  agenthub.client-integration.artifact/1.
---

# AgentHub Code Review Skill

Follow this procedure when performing a structured code review for an AgentHub
worker task.

## Security and Scope Guardrails

- **Outputs scoping**: Write `outputs/review.json` and `outputs/artifact.json`
  strictly as regular files inside the attempt `outputs/` directory (no
  symlinks or junctions).
- **Zero secret access**: Never read, inspect, print, or persist credentials,
  OAuth tokens, cookies, CSRF tokens, or files under `~/.gemini/`. Never
  modify global `~/.gemini/config/*`.
- **Read-only inspection**: Do not alter source artifacts under review unless
  explicitly instructed by the task specification.

## Steps

1. Inspect all files listed in `target_files` for correctness, edge cases,
   security hygiene (no secret reads, no path traversal, no permission bypass),
   and test coverage.
2. Write structured findings to `outputs/review.json` with severity levels
   (`critical`, `high`, `medium`, `low`, `info`), affected file/line, and
   concrete remediation notes.
3. Write `outputs/artifact.json` conforming to
   `agenthub.client-integration.artifact/1`:

```json
{
  "schema": "agenthub.client-integration.artifact/1",
  "task_id": "<task_id>",
  "run_id": "<run_id>",
  "attempt_id": "<attempt_id>",
  "role": "review",
  "status": "OK",
  "files": ["review.json"],
  "approved": true,
  "finding_count": 0
}
```

## Validation

- Confirm both `outputs/review.json` and `outputs/artifact.json` exist as
  valid JSON regular files under `outputs/`.
- Verify `"schema": "agenthub.client-integration.artifact/1"` is set in
  `outputs/artifact.json`.
