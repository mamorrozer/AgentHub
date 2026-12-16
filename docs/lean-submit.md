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
resulting summary.json and module-evidence.json. Resume does not regenerate the
submit receipt. Unknown launches remain charged.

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
