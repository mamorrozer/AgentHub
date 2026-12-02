---
name: agenthub-implement
description: >-
  Use this skill when executing an AgentHub implementation task inside an
  Antigravity worker session to produce clean, well-typed modules and verified
  outputs/artifact.json metadata under agenthub.client-integration.artifact/1.
---

# AgentHub Implementation Skill

Follow this procedure when implementing a module for an AgentHub worker task.

## Security and Scope Guardrails

- **Outputs scoping**: Write all generated code and metadata strictly as
  regular files inside the attempt `outputs/` directory (no symlinks or
  junctions, no writes outside the assigned attempt workspace).
- **Zero secret access**: Never read, inspect, print, or persist credentials,
  OAuth tokens, cookies, CSRF tokens, or files under `~/.gemini/`. Never
  modify global `~/.gemini/config/*`.
- **Single-launch discipline**: Complete the task cleanly in a single run; never
  replay launches or invoke Codex/OpenAI models or paid overages.

## Steps

1. Review the task specification, `task_id`, `run_id`, `attempt_id`, and
   declared `expected_artifacts`.
2. Write clean, well-typed target module(s) under `outputs/` (for example
   `outputs/<target_module>`).
3. Run a local syntax or smoke check on the generated module(s) using the
   workspace Python interpreter when available, keeping all temporary files
   inside the attempt directory.
4. Write `outputs/artifact.json` conforming to the
   `agenthub.client-integration.artifact/1` schema:

```json
{
  "schema": "agenthub.client-integration.artifact/1",
  "task_id": "<task_id>",
  "run_id": "<run_id>",
  "attempt_id": "<attempt_id>",
  "role": "implement",
  "status": "OK",
  "files": ["<target_module>"],
  "summary": "Concise summary of implemented behavior."
}
```

## Validation

- Confirm every file listed in `expected_artifacts` exists as a non-empty
  regular file under `outputs/`.
- Validate that `outputs/artifact.json` parses as valid JSON with
  `"schema": "agenthub.client-integration.artifact/1"` and `"status": "OK"`.
