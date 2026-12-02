# TASK25 integration patch

The bridge is delivered as a real patch, not only as a design note. It applies
to the frozen TASK25 tree and is tested on a throwaway copy.

## 1. Files

| File | Change |
|---|---|
| `src/launch_bridge.py` | new `LaunchObservation` and `from_results` projection |
| `src/adapter.py` | `OutboxGateBridge.accept_with_launch` call point |
| `src/__init__.py` | exports `launch_bridge` |
| `tests/test_launch_bridge.py` | patch-local tests |

No TASK25 file in the frozen tree was modified. The patch only applies to a
copy under a temporary directory.

## 2. Actual call point

```python
observation = LaunchObservation.from_results(
    authority_result, launch_result, outcome_result)
outbox = bridge.accept_with_launch(
    business_state_key=..., business_state={...},
    event_id=..., idempotency_key=...,
    authority_result=authority_result,
    launch_result=launch_result,
    outcome_result=outcome_result)
```

`accept_with_launch` delegates to the existing
`accept_with_observation`, so TASK25 keeps its idempotent outbox and
acceptance receipt semantics. It does not introduce a second durable state
machine.

## 3. Acceptance gate

`LaunchObservation.from_results` is deliberately strict:

- `authority_result["status"]` must be exactly
  `REVIEW_ACCEPTED_TEST_ONLY`;
- `launch_result["status"]` must be `STARTED` and `pid > 0`;
- `outcome_result` must be `OUTCOME` / `SUCCEEDED` / `tree_empty is True`;
- the outcome's `launch_fact_sha256` must equal the launch's `fact_sha256`;
- artifact/stdout/stderr/fact fields must be 64-hex SHA-256 strings.

A timeout, nonzero exit, `UNKNOWN`, `NOT_STARTED`, a bare Host outcome or a
hand-built adapter dict is rejected with `INVALID_ARGUMENT`; it can never
become an accepted TASK25 step.

## 4. Payload

The outbox payload includes:

```json
{
  "source": "A6.3_LAUNCH_BROKER",
  "test_only": true,
  "launch_id": "...",
  "grant_id": "...",
  "attempt_id": "...",
  "executor_pid": 1234,
  "process_start_time_utc": "...",
  "launch_fact_sha256": "...",
  "outcome_fact_sha256": "...",
  "artifact_sha256": "...",
  "stdout_sha256": "...",
  "stderr_sha256": "..."
}
```

The `source` value is the audit marker separating this real launch projection
from synthetic adapter data.

## 5. Applying

The patch is LF text. TASK25 may be checked out with CRLF settings; apply with
`--ignore-whitespace`, and use `--check` first:

```powershell
git apply --check --ignore-whitespace patch/task25_launch_bridge.patch
git apply --ignore-whitespace patch/task25_launch_bridge.patch
```

The actual result is in `evidence/TASK25_PATCH_RESULTS.json`:

- `git apply --check --ignore-whitespace`: exit 0
- `git apply --ignore-whitespace`: exit 0
- patch tests (`test_launch_bridge.py`): 2/2 passed
- live integration (`test_task25_live.py`): 1/1 passed, with
  `AH30_TASK25_PATCHED` pointing at the patched copy

The live test launches the real synthetic worker through the A6.3 Host and
projects the accepted result into TASK25's outbox. It does not use a model,
MCP, or a real external command payload.

## 6. Why this is not a separate execution path

TASK25 only sees a signed, verified launch result after the Authority has
already checked the artifact and run the Reviewer. The patch does not
consume Grants, spawn processes, sign facts, or weaken any TASK25 gate. It is
one-way projection from A6.3 evidence to the durable outbox.
