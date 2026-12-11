# Production Host Lifecycle Hardening Test Report

## Environment

- Branch: `feat/v05-host-lifecycle-hardening`
- Base: AGY A2 final `cc9a9c8d915bc56eb1cfbae1439fee31a5621575`
- Interpreter: CPython 3.12.10 (`C:\Users\Song\AppData\Local\Programs\Python\Python312\python.exe`)
- Dependency source: repository `wheels/` via `requirements.lock`, installed with `pip --no-index` into an isolated temporary target; no global Python packages changed.
- Tests use unique `AGENTHUB_TEST_DATA_ROOT` directories under `D:\AgentHub\temp` and synthetic inputs, temporary SQLite journals, disposable local processes and Windows API test boundaries.
- No provider API, CLI login credential, production SCM service, real account, ACL, firewall, or elevated permission was used.

## Final evidence

Raw logs in [`docs/host_lifecycle_evidence`](host_lifecycle_evidence/) include full test output and an `EXIT_CODE` footer.

The commands use `$py` set to the interpreter above and run from the B worktree
root, with `AGENTHUB_DATA_ROOT_MODE=test`, a unique
`AGENTHUB_TEST_DATA_ROOT=D:\AgentHub\temp\<run-id>`, and
`PYTHONPATH=<worktree-root>;D:\AgentHub\temp\agenthub-v05-host-lifecycle-testdeps-20261211`:

```powershell
& $py -B -X utf8 -m unittest discover -s tests -p 'test_production_*.py' -v
& $py -B -X utf8 -m unittest tests.test_v05_execution_tiers tests.test_v05_binding_scope tests.test_final_core_safety tests.test_h01_authority -v
& $py -B -X utf8 -m unittest discover -s client_integration/tests -p 'test_*.py' -v
& $py -B -X utf8 -m unittest discover -s tests -t . -v
```

The clean A2 baseline used the same four commands from the A2 worktree, with its
own unique temporary data root. Dependency installation was:

```powershell
& $py -m pip install --no-index --find-links .\wheels --target D:\AgentHub\temp\agenthub-v05-host-lifecycle-testdeps-20261211 -r requirements.lock
```

| Suite | Result | Evidence |
|---|---|---|
| B Production Host (`test_production_*.py`) | 126 tests, PASS (exit 0) | [B_PRODUCTION_HOST_FINAL.txt](host_lifecycle_evidence/B_PRODUCTION_HOST_FINAL.txt) |
| B core security regression (44 required modules) | 44 tests, PASS (exit 0) | [B_CORE44_FINAL.txt](host_lifecycle_evidence/B_CORE44_FINAL.txt) |
| Client Integration | 111 tests, 13 failures, 4 errors (exit 1) | [B_CLIENT_INTEGRATION_FINAL.txt](host_lifecycle_evidence/B_CLIENT_INTEGRATION_FINAL.txt) |
| Same Client Integration suite on clean A2 baseline | 111 tests, 13 failures, 4 errors | [A2_CLIENT_INTEGRATION_BASELINE.txt](host_lifecycle_evidence/A2_CLIENT_INTEGRATION_BASELINE.txt) |
| Full Python suite on clean A2 baseline | 662 tests, 7 failures, 7 errors, 5 skipped | [A2_ALL_TESTS_BASELINE.txt](host_lifecycle_evidence/A2_ALL_TESTS_BASELINE.txt) |
| Full Python suite on B | 695 tests, 7 failures, 7 errors, 5 skipped (exit 1); every failure and error test name matches clean A2 baseline. | [B_ALL_TESTS_FINAL.txt](host_lifecycle_evidence/B_ALL_TESTS_FINAL.txt) |

The Client Integration failure counts and all 17 failure/error test names match
the clean A2 baseline; the full suite likewise has the same 7 failure and 7 error
test names as A2. These failures predate B. They cover stale client validation
expectations, configuration/handoff differences, MCP subprocess dependencies,
and assumptions that a deterministic local profile provides a real low-privilege
run. They are not converted to passes or skipped by B. The final 695-test run was
executed after all source changes; B's additional 33 tests did not add failures,
errors, or skips relative to the clean A2 failure/error identities.

## Fault injection coverage

The B Production Host suite includes deterministic cases for: parent process exit
with a live child; whole-Job timeout and failed cleanup; cancellation and teardown;
ResumeThread identity drift; signing and persistent-store failures; transaction
rollback; restart recovery to `UNKNOWN`; replay after reopen; nonce saturation and
replay; truncated/expired pipe requests; stop during blocked I/O; repeated or
wrong service-instance requests; missing production providers; canary proof and
security-policy drift between prepare and start; and missing/mismatched expected
scope. Signed external anchor head/append receipts are checked against fresh
challenge nonces and a disposable test-only key catalogue, including invalid
signature, stale-head replay and stale snapshot rejection.
Each induced uncertain outcome remains blocked/unknown and cannot trigger
automatic retry.

## Interpretation

- Test results establish `SYNTHETIC_PASS` for the tested lifecycle and Windows
  primitives only.
- Local disposable process and named-pipe tests exercise the actual OS primitives
  in a test context; they do not establish an independent production identity,
  filesystem isolation, network boundary, or trusted service deployment.
- AGY A2 code and its regression tests are unchanged and were tested separately at
  the clean A2 baseline. B tests import and exercise the A2 qualification gate.
- Real low-privilege qualification, production service startup, L01 production
  caller wiring, external replay-anchor deployment, and real Provider execution
  remain `BLOCKED` or `NOT_RUN` as recorded in `RESULT.json`.
