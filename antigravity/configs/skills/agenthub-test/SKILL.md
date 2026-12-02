---
name: agenthub-test
description: >-
  Use this skill when executing an AgentHub testing task inside an Antigravity
  worker session to author stdlib unittest suites, run verification, and emit
  outputs/artifact.json under agenthub.client-integration.artifact/1.
---

# AgentHub Testing Skill

Follow this procedure when writing and executing verification tests for an
AgentHub worker task.

## Security and Scope Guardrails

- **Outputs scoping**: Write all test files and test reports strictly as
  regular files inside the attempt `outputs/` directory (no symlinks or
  junctions, no writes outside the assigned attempt workspace).
- **Zero secret access**: Never read, inspect, print, or persist credentials,
  OAuth tokens, cookies, CSRF tokens, or files under `~/.gemini/`. Never
  modify global `~/.gemini/config/*`.
- **No permission bypass**: Never pass `--dangerously-skip-permissions`,
  `--yolo`, `--auto`, or `--no-sandbox`.

## Steps

1. Inspect the target module(s) and declared `expected_artifacts`.
2. Author stdlib `unittest` test file(s) under `outputs/` (for example
   `outputs/test_module.py`) covering normal behavior, boundary inputs, and
   error paths.
3. Execute the test suite and capture exact pass/fail counts without skipping
   or relaxing assertions.
4. Write `outputs/artifact.json` conforming to
   `agenthub.client-integration.artifact/1`:

```json
{
  "schema": "agenthub.client-integration.artifact/1",
  "task_id": "<task_id>",
  "run_id": "<run_id>",
  "attempt_id": "<attempt_id>",
  "role": "test",
  "status": "OK",
  "files": ["test_module.py"],
  "test_summary": {
    "tests_run": 0,
    "failures": 0,
    "errors": 0
  }
}
```

## Validation

- Confirm the test file and `outputs/artifact.json` exist as regular files
  under `outputs/`.
- Confirm `outputs/artifact.json` is valid JSON with
  `"schema": "agenthub.client-integration.artifact/1"` and `"status": "OK"`
  only when all executed tests pass.
