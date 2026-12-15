# AgentHub Dispatcher v0.3.0 architecture and state authority

## Adapter boundary

`adapters.unified.UnifiedAdapter` is the v0.3 public operation/result boundary
for both legacy `AgentAdapter` and `ClientAdapter` implementations. It presents
the same operation set and `agenthub.adapter-result/1` envelope. Unsupported,
blocked, manual-only and unverified capabilities remain distinct. A declared
`UNSUPPORTED`, `BLOCKED` or `MANUAL_REQUIRED` capability prevents a backend
call. The envelope keeps backend evidence in `data`, removes sensitive fields
by key at any nesting depth and carries the seven coordination identifiers.
Evidence paths are not marked verified unless the backend reports and verifies
their digest through its existing result path.

Leader uses the facade for health, launch/resume, poll, cancel, result read and
artifact reconciliation. PlanRunner uses the facade for the actual
`dispatch_artifact` process boundary and stores its result envelope in the
plan-run verification record. Plan-specific gate, fencing and trusted process
evidence hooks remain delegated to the same AgentAdapter; this preserves the
existing launch authorization sequence and does not execute a second dispatch.

## State authority (databases stay separate)

| State | Authoritative writer | Store / evidence |
|---|---|---|
| Cross-client task queue, task outcome, Leader review | `Leader` | `leader.sqlite3`; immutable `leader_task_events` for manual stale settlement |
| Plan DAG/step status, lease epoch, attempt, plan launch cap | `PlanRunner` through fenced `PlanStore` transactions | `plan_state.sqlite3` plus `PLAN_RESULT` and per-attempt evidence |
| Per-run CLI reservation, launch count, session/result reference | `PlanRunner` through `ledger.py` | `ledger.sqlite3` and CAS event records |
| OS process start/exit and raw streams | `ProcessSupervisor` | per-run `supervisor-attempt.json`, `launch.json`, `outcome.json`, stdout/stderr |
| Cross-layer association and comparison events | `Leader` | append-only `plan_links` and `plan_link_events` in Leader's own DB |

No database migration copies rows between these stores. The association key is
`leader_task_id + plan_id + step_id + attempt_id`, and its immutable mapping
also names `run_id + client_id + session_id`. A link cannot bind a run from a
different Leader task/client, and one attempt cannot be rebound. Reconciliation
reads the Leader row and a caller-supplied PlanStore snapshot, appends an event
with actor, reason and hashed evidence references, and reports `MATCH`,
`DIVERGED` or `IDENTITY_MISMATCH`. It never silently rewrites either status.
Human stale-run settlement similarly needs an actor, reason and evidence.

Evidence references must include a SHA-256, but Leader records the caller's
reference; it does not open that path or recalculate the digest. This is an
audit trail, not an identity or evidence-authentication boundary.

The current CLI exposes `link-plan-step`, `reconcile-plan-step` and `plan-links`.
The APIs are usable for evidence-backed manual association. They do not yet
make PlanRunner's L1 launch automatically go through Leader, and therefore a
live PlanRunner L1 run without a Leader task remains outside the linked
cross-client workflow. The acceptance item for automated Leader/PlanRunner
reconciliation must remain partial until that route and its crash windows are
covered end to end.

## Recovery and budgets

`ProcessSupervisor` run directories are single-use. An exclusive attempt marker
is fsynced before stdout/stderr are opened, so a second supervisor cannot
truncate prior evidence. `attempt_id` is copied to the marker, launch/outcome
facts and trusted launch proof. Invalid, non-finite and non-positive timeouts
are refused before launch. A process-start uncertainty retains the reservation;
unknown outcomes cannot auto-replay or change model profile.

PlanStore owns plan/step launch caps and ledger events own the per-run history.
Their existing invariant and manual reconciliation tests remain separate from
Leader's client launch budget. No total budget is inferred by adding their
counts; reconciliations compare the correct owner records for the same run.

## CLI and MCP evidence

A real CLI process, parsed JSON terminal event, session ID and artifact digest
can establish `CLI_ARTIFACT_PASS`. It cannot establish `MCP_SUBMISSION_PASS`.
Only a genuine client-side Worker MCP submission observed through Leader
readback could establish that separate status. A local Leader acceptance after
L0 artifact checks is recorded independently from an OpenCode review result.

## WorkBuddy and OS isolation

The WorkBuddy Open API mock-tested candidate is retained under
`workstreams/workbuddy` pending OAuth scopes and human authorization. It does
not claim a server session, terminal result, resume or cancellation where the
official API documents none. OS isolation remains `NOT_VERIFIED`; prompt policy,
CLI approval settings, XDG separation and work directories do not prove an
NTFS access denial.
