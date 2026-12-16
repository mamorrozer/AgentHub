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

The default route for a single production path or a same-stem declaration and
implementation without regression is DIRECT, with zero launches. An explicit
independent=true requests the full team. This heuristic comes from the expensive
FrameSampler trial. It does not predict account charges. Prefer direct work if
a change is trivial even when it touches multiple files.

The submitter freezes the brief and explicit file contents in request.json.
A separate process owns the run lock, permits at most five launches, and writes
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
