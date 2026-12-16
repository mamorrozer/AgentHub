# Local C++17 controller

Use this for independent WSL-buildable modules. The Windows launcher must forward
`if /i "%~1"=="submit" goto lean` before its MCP fallback. The Python entry point
is `python -m agenthub_orchestration.lean submit brief.json --strategy "plan" --wait`
with this checkout's src directory on PYTHONPATH.

Give goal, headers, sources, read-only context headers, one optional original
regression test and a new test path. The working root is the caller's current
project. Use the installed skill for the JSON form. Only local tasks approved for
the DS Flash CLI qualify. The temporary working directory is not a sandbox.
Worker code runs locally. The controller never applies candidates to the project.

The cold-start route for a single production path or a same-stem declaration and
implementation without regression is DIRECT, with zero launches. An explicit
independent=true requests the full team. This heuristic comes from the expensive
FrameSampler trial. It does not predict account charges. Prefer direct work if
a change is trivial even when it touches multiple files.

The submitter freezes the brief and explicit file contents in request.json.
A separate process owns the run lock, permits at most two single-mode or five team-mode launches, and writes
delivery.json after checking manifest hashes, review and matrix results.
--wait waits on the process handle. Integrations should consume only the terminal
response. Without --wait the response only acknowledges submission. There is no
guarantee of survival across logout, job-object termination or reboot and no
automatic chat callback. Preserve the run ID. Never submit a second copy on
timeout. After a controller crash use --resume with that ID and inspect the
resulting summary.json and module-evidence.json. Mixed resume regenerates delivery.json. Other modes retain the original receipt. Unknown launches remain charged.

## Shared lessons

lean_lessons.py only includes short reviewed rules. Add a rule after a test can
distinguish a good implementation from a bad one. Input comes from the goal,
never another task's messages. Matches are recorded in module-evidence.json.
The state change counterexample is recorded in edge-vision-rtsp-cpp commit
035694f under evidence/retarget. The layout regression is in 7af67ce under
evidence/inspection. The counter rule concerns the window-health experiment.
No automatic training or raw history sharing occurs.

## Cost calibration

Use --explain for an offline decision. --mode single and --mode team are
controlled overrides for comparisons. SINGLE requires an existing regression
and cannot replace independent=true. Review remains with the lead in SINGLE.
TEAM and SINGLE can occupy separate Doubao lanes for independent inputs. Each
has its own run lock and candidate folder. Never merge overlapping outputs
without reconciling the baseline. Same-lane contention can return BLOCKED.

After independent comparison the lead runs
`AH.cmd compare DIRECT_UUID WORKER_UUID --accepted-run run-ID` or
`--rejected-run run-ID` for a candidate that passed local gates but failed
external acceptance. The operator attests to equal tasks and scopes. Only
complete single-turn comparisons are eligible. Unlabelled compare is read-only.
The local economy.json stores aggregate ratios, run identifier, pair hash,
scope and verdict. Repeating the same label does not add another sample.
Re-label only to correct a verdict. No raw source or chat enters that history.

Scopes are one production path, paired header/source and broader changes.
Tasks below 60 goal characters in small scopes stay local. On the last 12
comparisons of the relevant mode and scope, require 25% median savings
for one example or 15% thereafter, plus 10 percentage points above 4x elapsed
time. A rejection in the last two samples favors direct execution. Permit a
repair at 35% median savings. These are policy choices, not fitted constants.
The proxy is uncached inputs plus outputs. Missing history falls back to the
original routing. Independent review always wins over savings.

## WB plus native execution

Use `--mode mixed` explicitly for a trusted local C++ module. The default
cost policy does not treat this as a cheaper TEAM. Scope both WB proxy channels
and the Doubao CLI before submission. The controller sends only the contract
and lead strategy for analysis, the goal and relevant headers to test design,
and the diff, contract and frozen test to review. A shortened review retry
retains production changes and the blind suite but omits public test changes.
Only the native implementation session can edit the candidate. Every text
attempt also consumes a slot from the six-launch cap. Refusals stop the job.
The proxy may report generated reasoning as output. Design and review request
ceilings are 8192 and 12288 with the existing 12288-byte final answer guard.
The cap is on launches, not billing or internal turns.

Prefer `--reference DIR` when there is a separately verified implementation.
This optional local folder contains corresponding production paths. It is
snapshotted into the local request manifest and only materialized for the
controller's reference check. Neither raw source nor logs from the reference
are placed in worker prompts. A disagreement allows one test revision before
implementation. Failure after revision stops the run. A simple constant-true
filter is not proof of test quality. Without a reference the controller cannot
reliably tell a mistaken expectation from a defect. Never expose sensitive
references to executable tests. Work directories are not OS sandboxes.

The flow benchmark in edge-vision-rtsp-cpp b21abfb retains a failed trial
as well as the accepted candidate. Its second trial needed a manual resume
after truncated review. Automatic shortening was added during that trial.

## External checks

Use `--mode single --external-verification` or set `external_verification: true`
in a native SINGLE job. This replaces the compile-and-test prompt with an
edit-only instruction. Only the controller is asked to run the configured
check. It does not revoke shell capabilities. See docs/evidence/issue-2.
