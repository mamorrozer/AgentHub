# Local C11, C++17 and Python controller

For a Python job use the same submit command and a brief with existing
Python sources, an existing unittest and a new test path. For example

```json
{"goal":"Preserve failure status across consecutive pytest summaries",
 "sources":["src/lib.py"],"regression":"tests/test_old.py","test":"tests/test_new.py"}
```

Only include the needed local modules using sources and optional context.
The check runs with the controller interpreter in isolated mode and adds
the candidate src and project root. It requires real passing tests in both
suites. A skipped, empty or failed suite cannot be hidden by the other.
Python supports DIRECT and SINGLE. Requesting a separate reviewer or a
C++ capability on this path fails before launch. SINGLE gives the lead
final review responsibility. Python and C++ keep separate calibration groups.

## C++17

Use this for independent WSL-buildable modules. Commands below assume AH.cmd is
on PATH or replaced with the full path to the local launcher. For managed
jobs configure AGENTHUB_LEAN_CLIENT as the absolute path to the installed
ah.py in the local launcher. A missing client blocks without invoking a worker.
The Windows launcher must forward
`if /i "%~1"=="submit" goto lean` before its MCP fallback. Run the checkout
launcher with its own interpreter. Leave PYTHONPATH set to the target
project's value. Exporting AgentHub's src directory can make the target
test command exercise a different version of a same-named module.

    "%root%\.venv\Scripts\python.exe" -I -X utf8 "%root%\scripts\lean_entry.py" %*

Give goal, headers, sources, read-only context headers or support sources, one optional original
regression test and a new test path. The working root is the caller's current
project. Use the installed skill for the JSON form. Only local tasks approved for
the DS Flash CLI qualify. The temporary working directory is not a sandbox.
Worker code runs locally. Submission leaves the working project untouched. Application requires a separate lead decision.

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
resulting summary.json and module-evidence.json. Resuming a submit job refreshes delivery.json. Unknown launches remain charged.

### Completing an incomplete public test delivery

For a new test under `tests/` omitted by a SINGLE worker or a C11 or C++
TEAM with an original regression, the controller saves the valid task edits in a local draft. The next repair starts from
those edits after a hash check. It runs only if both the original launch
budget and the repair cap allow it. An incomplete draft cannot become a
candidate. A missing existing file, invalid output or changed draft still
blocks delivery. TEAM retains its independent review slot. Inspection,
MIXED and dispute workflows retain their separate test ownership rules.
C++ implementation instructions include the complete public check chain.
The blind matrix stays separate. Normal candidate checks and lead review
remain required.

Python workers receive the two exact unittest discovery patterns. This
also covers suites whose filenames do not start with `test`. The controller
checks each suite separately. The log reader counts standard unittest,
pytest and CTest summaries together even when the outer command exits
zero. CTest summary lines alone cannot establish individual skip counts.

## Shared lessons

lean_lessons.py only includes short reviewed rules. Add a rule after a test can
distinguish a good implementation from a bad one. Input comes from the goal,
never another task's messages. Matches are recorded in module-evidence.json.
The state change counterexample is recorded in edge-vision-rtsp-cpp commit
035694f under evidence/retarget. The layout regression is in 7af67ce under
evidence/inspection. The counter rule concerns the window-health experiment.
No automatic training or raw history sharing occurs.

## Cost calibration

Use --explain for an offline decision. Its shadow field is advisory only
and signals risky or mechanical work. AH.cmd stats --runs counts local
outcomes across retained runs, including missing summaries and delivery
blocks. AH.cmd stats alone shows recent channel protocol and check results.
 --mode single and --mode team are
controlled overrides for comparisons. SINGLE requires an existing regression
and cannot replace independent=true. Review remains with the lead in SINGLE.
Two independent Doubao native jobs can run concurrently, including two SINGLE
jobs. Each prefers its original slot and can take the other slot when free.
If both slots are busy, the local controller waits for at most the smaller
of the native timeout and 180 seconds. A queue timeout blocks before admission.
The controller rechecks the enabled worker and uses the same shared quota,
cooldown and per-run budget after acquiring the slot. It never retries a
charged session to resolve contention. Other channels retain their own locks.
Queue time for all-native jobs appears separately in sum_seconds.queue.
After admission the scheduler reserves the native lane for at least 180
seconds or the execution timeout plus 60 seconds, whichever is longer.
Normal completion releases the lease early. Expiry after a crash releases
capacity only. It cannot refund or reissue the charged attempt.

For Python symbol edits the controller accepts one AH_CONTEXT.json with a
single key (function, interface or references) and a name from lookup.
References give relative line numbers inside approved functions only.
The response is capped at 4,000 characters. The next turn must implement.
A scoped test failure can report names of tests in the submitted suite.
See the [paired trial records](evidence/r18-autonomy/README.md).
Keep separate candidate directories and reconcile overlapping edits before applying.

After independent comparison the lead runs
`AH.cmd compare DIRECT_UUID WORKER_UUID --accepted-run run-ID` or
`--rejected-run run-ID` for a candidate that passed local gates but failed
external acceptance. A completed comparison with a failed or blocked run
can also use --rejected-run. Record a lead takeover with --takeover-run.
These outcomes count against automatic delegation. The operator attests to equal tasks and scopes. Only
complete single-turn comparisons are eligible. Unlabelled compare is read-only.
The local economy.json stores aggregate ratios, run identifier, pair hash,
scope, verdict, both token counters, wall times and reported repair counts. Repeating the same label does not add another sample.
Re-label only to correct a verdict. No raw source or chat enters that history.

Auto routing is local and makes no extra model calls. Run
`AH.cmd submit brief.json --explain` for a decision without dispatch or
`AH.cmd stats --routing` for an offline threshold sweep. These commands
do not update labels. Independent checks take precedence. Small one-file
or header/source tasks with goals under 60 characters stay local.

Within a language, production scope and execution mode, consider the last
12 paired verdicts. Match task family, risk flag, header presence and local
check presence. Rank by the sum of differences in goal length bins
(60/200/500) and context file count (capped at three). Keep up to five
neighbors within distance two, preferring newer ties. Older requests can
supply these coarse attributes locally without rewriting history. A wholly
unattributed bucket retains the old broad grouping. An unseen type uses the
normal fallback subject to a recent quality stop. A rejected or taken-over
task among the last two comparable verdicts prevents automatic delegation.
Explicit modes still require all applicable checks.

For C++ with a regression and a header/source pair or broader scope,
compare TEAM and SINGLE separately. A recent comparable rejection in
either mode stops automatic delegation. Risk-flagged cases keep TEAM or
DIRECT. Broader scopes need at least two comparable SINGLE verdicts to
consider SINGLE. A same-stem pair retains its one-match option. Rank
eligible modes by savings minus their own threshold, preferring TEAM on
a tie. Below threshold the lead handles the task. Cold starts keep the
original fallback. These heuristics do not change Python or C11 worker
counts or allow overriding independent review.

`--explain` shows the evaluated mode and, when both qualify, the margins
in percentage points. Replay uses the same selection before sweeping the
base threshold. It excludes rows where the evaluated worker mode differs
from the recorded one. See `unscored_reasons` for these exclusions,
missing profiles, short local work, unsupported modes and missing matches.

The primary cost proxy is uncached inputs plus outputs. Also calculate a
sensitivity estimate by charging each arm the larger of their first
uncached inputs. Take the lower saving when both estimates exist. Failed
delivery cannot earn savings. Use the lower of the mean and median.
Require 25% for a single match or 15% thereafter, plus 10 percentage
points if median runtime exceeds 4x. Permit a repair at 35% on a selected
delegated route. These thresholds are heuristics. A replay tries base
thresholds of 5%, 15% and 25% in chronological order with earlier labels
only. It reports equal-weight savings vs direct on matched jobs, including
zero for jobs left direct. It excludes cold starts and counts failed
delegations separately. It does not auto-tune or estimate provider billing.
See the [comparison and replay](evidence/router/README.md).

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

## Resolving disputed C++ checks without a reference

From the target root, submit once and wait for the receipt. For an existing
WB matrix use the first command. For a new mixed job use the second.

```powershell
AH.cmd submit brief.json --resolve acceptance.cpp --reconcile --strategy "Keep all inputs and old regression" --wait
AH.cmd submit brief.json --mode mixed --reconcile --strategy "Preserve old APIs" --wait
```

Use a trusted local matrix with numbered AH_CASE lines, exit 1 on assertion
failure, at least 50 cases, and an explicit regression in the brief. The
existing matrix stays outside the input list. The brief's test path must be
new. The output there contains the revised matrix. In MIXED the revised
matrix is separate from the implementation tests. Inspect acceptance-revised.json
and matrix-revised.json in the run folder if needed. No project files are
automatically replaced. Resume the same run with AH.cmd --resume run-ID.

The default caps remain 4 attempts for RESOLVE and 6 for explicit MIXED.
Choosing --reconcile at submission reserves up to 5 or 8 respectively.
There is no increase on resume. A no-reference first-round MIXED matrix
failure goes through the dispute check before production rework. Nonrepeatable
failures, unsupported expressions, insufficient budget and uncertain answers
stop the job. Passing jobs skip inference. Reference-backed jobs keep their
original gates.

Supported failing cases are up to ten isolated, one-line C++ string checks
such as `check(render(make(1,2)) == expected);`. The contract must specify
compact JSON object output in a fixed key order. Keep inputs self-contained.
The probe compares actual and expected bytes and binds each difference to
its failing case. Two WB Flash sessions on different routes independently
derive outputs from the goal and input calls. Neither receives the patch,
observations or old expectations. A bounded recheck only sees disputed calls
and must quote the goal. Match each answer separately to an initial prediction.
A third answer or missing prediction leaves the case UNRESOLVED. Structural
JSON equality alone never overrides a byte comparison. For a formatting-only
disagreement stop and request clarification. decisions.json preserves the
other findings even when no patch can be applied.
The sessions can share systematic errors because the model family is the same.

The controller can replace only a disputed expected value or remove the
recognized always-true suffix from an inequality. It replays every case.
Only confirmed code failures reach the implementer. The old regression,
corrected matrix, review and delivery checks remain mandatory for RESOLVE.
Read dispute.json, votes.json and optional recheck.json for local diagnostics.
An independent holdout remains valuable. See edge-vision-rtsp-cpp
evidence/disputes for a recorded run and offline replay.


## C11 host verification

Use the same submit brief. Set test and regression to tests/*.c. Supply editable
headers and sources with .h and .c suffixes, respectively. They may be new.
Use context for frozen headers and C dependencies. Include roots and file
parents are inferred. This profile is for heap-free embedded C built on WSL.
It requires gcc, nm and awk. It checks allocation symbols on a relocatable
production object, links the original and new suites separately and runs both
with Werror, ASan and UBSan. The new test must emit at least ten distinct
AH_CASE lines. Exit zero by itself cannot complete this check.

SINGLE is the inexpensive option. Set independent=true for TEAM with a WB
DeepSeek Flash code and test review after the local checks. The C tests
belong to the implementer. A separate hidden verifier can use --gates.
The cap is two launches for SINGLE or four for TEAM with one repair permitted.
Hardware is marked NOT_RUN. See docs/evidence/c11 for the recorded experiment.

## Local project checks

Add `--gates checks.json` to a delegated submit command. Use only trusted
local commands and scripts. The files and commands stay local, separate from
Worker prompts and candidate outputs. Checks run on temporary copies, with the
same OS permissions as the caller. DIRECT does not launch checks or workers.
RESOLVE does not accept this option.

```json
{"files":["tests/oracle.py"],"checks":[{"name":"wire",
 "argv":["wsl.exe","--exec","python3","tests/oracle.py"],
 "success":"WIRE PASSED","repair_exit":22,"hint":"Recheck byte ordering",
 "timeout":90}]}
```

Use a dedicated assertion exit and a short public hint together, or omit both.
A zero exit must include the configured complete success line. The first
mapped failure requests repair within the existing cap. Missing markers,
unmapped exits and environment failures stop before review. A retry reruns the
checks against the new candidate. Local inputs are frozen on submission.
Keep the check files separate from sources and context. Check names and hints
are public. Do not place private data there. No raw check output is forwarded.
These checks protect hidden tests from routine context sharing, not from code
executing on the host. Review the diff before application.

The terminal receipt includes sum_seconds for Worker calls, verification copy
and local check durations. Parallel times can overlap. Unknown timings are null.

## Worker repair and review

A native C++ acceptance designer can prefix a unique case ID with
`normal.`, `edge.`, `state.`, `invalid.`, `compat.` or `numeric.`.
Failed cases are counted by category. Other IDs contribute to `other`.
The implementation worker receives counts and a fixed repair instruction,
without blind case IDs, inputs, expected values or test source. Existing
numeric matrices still work. The independent suite and its ID hash stay
fixed across normal repairs. Dispute resolution retains its own rules.
The C11 host gate requires one standalone new-suite delimiter and reports
grouped failures even when the new test executable exits nonzero.

For text module jobs the controller checks whether a distinct eligible
review route remains after a proposed implementation call. It reserves
calls for pending batches and review, including after a truncated batch
splits. The original implementer can repair when changing workers would
leave no reviewer. This checks configured routes. Actual availability,
cooldown and quota are checked at launch.

`AH.cmd stats --runs` includes controller outcomes grouped by execution
mode. First-pass and repaired checks require a recorded repair count.
Delivery blocks take precedence. Missing evidence is counted as unknown.
Operator verdicts are reported separately under `comparisons`.

`AH.cmd stats --health` explains route ranking for the last 24 hours.
Each role and route has two independent windows of up to 32 attempts.
The first excludes interrupted and refused calls and counts successful
responses without a known check failure. The second includes checked
outputs only. Any failed gate counts against that ticket once. Either
window triggers a degradation signal at five or more samples and a
success rate of one third or less. Within the same priority tier the
smoothed check rate takes precedence once five checks exist, otherwise
it is neutral. Explicit priorities, role filters and launch limits remain
in effect. This history measures local checks, not operator acceptance.

## Lead review on delivery and resume

The controller records SHA-256 digests of the production and complete
patches when it writes new split reviews. Delivery and resume check both
patches against the recorded digests before reporting `patches_verified`.
Legacy evidence without these hashes remains readable without that claim.
A failed recheck replaces any previous success receipt with BLOCKED.
The lead still owns final review even if a worker reviewed the output.

Verified production diffs up to 3,200 characters and 100 lines are
included in the terminal response. The original 1,000-character limit
also accepts shorter patches regardless of line count. For larger
diffs, `review_dir` locates the full files and `review_index` shows up to
five changed production paths by line churn with up to four candidate
line locations per path. The index has a 720-character JSON limit.
`production_files` counts all changed production files. Inspect
`production.patch` for the full production diff and `review.patch` for
tests and production together. Neither patch is automatically applied.

## Local check availability

Before the first implementation call on planned local jobs, the controller
looks for the primary check executable. Native jobs also check configured
compatibility, matrix and project executables. This lookup does not run
the programs, parse shell scripts, or validate tools inside WSL.
Candidate-relative executables and supplied files are deferred until
verification. A known missing host executable blocks dispatch.
A native check that fails to start blocks delivery without triggering
a model repair or assigning a failed check to the implementation.
See `check_environment` under `AH.cmd stats --runs`.

## Recovering completed implementation turns

After validating the scoped outputs of a native implementation turn, the
controller atomically stages their text, hashes and attempt ticket in
`native.json`. If writing the candidate is interrupted, resume checks
the round and the latest completed implementation ticket, rewrites the
candidate from the staged outputs, then runs normal verification and
review. The verify checkpoint drops the temporary text. A missing or
uncertain attempt, changed staged output or unknown phase blocks recovery.
A crash before staging can still require inspection.

New Python submissions run the original and added unittest suites in
separate interpreters. Each suite must finish successfully, run at least
one effective test and leave its own completion marker. The two processes
share the disposable project directory. This separates interpreter state
only. Existing saved jobs retain their original commands.

For compiler and traceback diagnostics, the controller resolves relative
paths and absolute paths inside the check copy, including WSL drive
mounts. An exact output path takes precedence over a basename match.
Historical logs without a recorded copy root use the longest known path
suffix. Private diagnostic text remains local.

## C++ dependencies and verified project handoff

The local Windows launcher forwards `apply` to the Lean CLI, alongside
`submit`. On another installation add `if /i "%~1"=="apply" goto lean`
before the launcher falls back to MCP. The same checkout launcher accepts
`apply` from the project root. For a Python src layout, pass the target
src path to the test runner, e.g. `$env:PYTHONPATH="$PWD/src"` in PowerShell.

C++ support files under src ending in .cpp can go in context. They
link into the new, original and blind checks without becoming editable.
With permission to share referenced headers, add `--local-headers` to
submit. It follows literal double-quoted .hpp lines under include/ or
tests/ from the scoped files, using the including directory first.
Use `--explain` to list additional inputs without dispatch. It handles
cycles and stops before a worker launch on missing headers or more than
12 additional headers or 48,000 bytes. This is a textual scan. It can
include inactive conditional branches and cannot infer macro-generated
or angle-bracket dependencies. List those separately or omit the flag.
No automatic source-file discovery takes place.

After reviewing the production diff and relevant tests, the lead may apply
a native submit job with a frozen regression and both patch hashes. Supply
a trusted local test argv after the separator. Do not reuse shell commands
from model output. An example for a Python project is

```powershell
AH.cmd apply run-EXAMPLE
AH.cmd apply run-EXAMPLE --reviewed REVIEW_ID --timeout 300 -- python -m unittest discover -s tests
```

The first form is an optional preview. The response to submit already
contains the review ID. The ID associates the review with the submitted
job, patches and tested file contents. It is not an authorization token.
The current project must match the frozen inputs and checks byte-for-byte.
Existing parent directories are required. A copy with identical inputs
is allowed. All touched output paths are rechecked after the local test.
A clean unittest, pytest or CTest summary is required. A bare zero exit,
empty suite, all-skipped suite or explicit CTest skips cannot certify it.

A failure restores only unchanged candidate edits. Concurrent edits cause
CONFLICT and are preserved. Interruption may leave a partial application.
Check PENDING and repeat the approved action only for a safe-to-repeat
test command. The command may run again. The command's own side effects
outside candidate paths are not rolled back. Repeating an applied job
with the same command returns the prior result without running the test
again. Use AH.cmd check to perform a fresh check. This operation never
stages, commits or pushes. Local file replacement is per-file and
does not provide isolation against concurrent writers.

See [two real C++ comparisons](evidence/rates/README.md).

## Does a new C++ test exercise the change?

For new C++ SINGLE submissions, the controller also compiles just the new
suite with GCC coverage in a fresh temporary copy after regular checks
pass. It uses gcov counts mapped to changed executable production lines.
The original regression does not contribute hits. A MISS identifies mapped changes
with zero hits. It also catches a trivial empty test main when gcov
shows only that test and no changed executable lines, as can happen for
uninstantiated templates. Unmapped compile-time assertions stay inconclusive. The controller requests a test-only
repair within the existing cap and checks the production bytes against
the preceding candidate. If the cap is exhausted, the run fails. The probe
has no worker calls of its own and returns only counts and up to four
production locations on a miss.

The new_test_lines field reports HIT for at least one line, not assertion
strength or full coverage. Header instantiation and compiler optimizations
can change the executable line count. NO_LINES, TOO_LARGE or UNAVAILABLE
indicate inconclusive coverage and do not certify test relevance.
They leave the original check and lead review requirements in effect.
The probe uses the existing WSL toolchain. No new dependency is installed.
See [queue validation](evidence/queue/README.md).

## Inspect one function before delegating

When a brief identifies an existing function, preview the relevant lines.
On the archived C++ queue checkout with the queue-push brief in the root
you can run the following command.

    AH.cmd submit brief.json --focus push --local-headers --ctest --prove-fix

Focus always runs locally and exits with zero provider attempts. A DIRECT
decision means work locally. If delegation is selected, replace the focus
option with the returned snapshot, preserving the same acceptance options.

    AH.cmd submit brief.json --expect SNAPSHOT --local-headers --ctest --prove-fix --strategy "Keep eviction atomic with successful insertion" --wait

Use an unqualified function name. This only searches the declared production
targets. Python uses AST positions. C and C++ use ordinary function headers
and approximate end positions. WINDOW is a bounded reading aid, never proof
of a complete function or of executed test cases. For clipped sections,
overloads, macros, missing definitions or uncertain invariants, inspect
the required lines locally. NOT_FOUND and AMBIGUOUS never trigger a launch.
The test index lists source symbols. Check the execution report for test counts.

The snapshot covers the goal, ordered inputs and targets, baseline suite,
selected execution mode and repair limit, verification options, registered
CMake content, references and local gates. A change stops dispatch before
spending. The lead can refine the strategy between preview and launch.
The preview snippet stays local. Only the digest is retained alongside
the usual dispatch metadata. The submission and apply checks are separate.

For newly submitted prove-fix jobs, test_review lists a bounded index of
the new suite. If the wrapper identifies a failure location, it shows the
corresponding lines from the verified candidate, without stderr or traceback
contents. The test reports the location. The lead still assesses its meaning.
Inspect the verified review.patch when the evidence is
incomplete. A source location cannot make an otherwise failed check pass.

If the controller exits under --wait without a delivery file, the launcher
records controller_exit and the number of attempts. The exit code belongs to
the controller process. A zero exit alone cannot prove a successful delivery.
Use --resume with the original run ID. An uncertain native implementation
attempt without a usable checkpoint remains blocked. The launcher does not
resend the request or change the budget.

See [controlled comparisons](evidence/lead-focus/README.md).

## Regression evidence on a frozen implementation

Use `--prove-fix` for an existing behavior that can be exercised on the
same public interface before and after a repair. This is an acceptance
option on Python unittest and C++17 SINGLE jobs. It does not turn a DIRECT
decision into a launch. The lead must run the comparison locally for DIRECT.
New APIs and independent review jobs use their normal checks.

The candidate must pass the new and original suites. The controller then
overlays only the new test on the original input bytes in a separate copy.
Python requires a unittest failure without test errors or unexpected successes.
C++ requires a clean Werror build, then exit 1 or SIGABRT with
`[FAIL] tests/name.cpp:line expected ...` from the new suite. The project's
EV_ASSERT macros work with NDEBUG. The wrapper emits a dedicated marker
and exit 42. Raw exit codes, crashes, build errors and zero tests do not
prove a regression. The marker is evidence of a test result, not a security
boundary or an independent judgment of the expected behavior.

If the new suite fails to distinguish the original, a repair can only
change that suite within the existing budget. A timeout on the original
blocks without charging for a repair. On success the short receipt includes
fix_proof=ASSERTION_TO_PASS. Application checks the saved results for the same
round and review ID. See [offline replay](evidence/fix-proof/README.md).

`AH.cmd stats --routing` also reports equal_start for each stage with
complete initial cache counters. Each comparison uses the larger initial
uncached input for both arms. The percentage uses summed adjusted totals.
The reversed field counts pairs where that adjustment flips the sign.
These are sensitivity estimates. They do not measure subscription consumption.
See [full project comparison](evidence/queue-push/README.md).

## Named CTest integration

For C and C++ projects that use a two-argument add_*_test helper, pass
`--ctest` with submit. The helper must be declared by function or macro
in the root CMakeLists.txt, with one matching one-line registration for
the original regression. Target names must match each test file stem.
Use --explain to preview the local insertion. No arbitrary CMake parsing,
multi-line declarations or automatic build command selection is implied.
Unsupported or ambiguous registrations fail before dispatch.

The root build file is frozen separately. It never enters the model's
input list. The receipt includes the exact insertion, anchored after the
original test, and the review ID covers the frozen build file. On DIRECT
the registration is only a suggestion. On approved application the
controller includes CMakeLists.txt in drift checks and rollback. Run
a trusted configure, build and CTest command with individual passing test
lines. A green total alone cannot satisfy this gate. The project check
needs both test names to have passed, not just a similar prefix.

Accepted --ctest comparisons require an APPLIED record with matching
review ID and named results. The caller still attests that both timed
sessions covered the same work. The routing ledger separates these
project_ctest observations from candidate-only samples, reports totals
by_stage, and never treats an unseen scope as proven savings.


## Advanced job reference

在项目根写 UTF-8 job.json，Windows 执行一次 AH.cmd job.json --limit 5，WSL 用 agenthub。默认豆包 DS Flash 实施与独立复核。只写需求和契约，验收细节交给独立 Worker。

    {"goal":"目标","leader_plan":{"strategy":"关键接口","risks":"约束","acceptance":"公开构建测试命令"},"harness":"native","workers":["doubao-dsflash"],"native_timeout":540,"max_repairs":1,"tasks":{"a.hpp":"实施","test.cpp":"测试"},"read_files":["a.hpp"],"check":["程序","参数"],"worker_acceptance":{"min_cases":10,"check":["wsl.exe","--","bash","-c","g++ -std=c++17 -DNDEBUG -Iinclude acceptance.cpp -o ac && ./ac"]}}

单头文件 C++17 功能需要独立矩阵时，优先精简 job.json，仅五键 {"preset":"cpp-header","goal":"契约","strategy":"主模型方案","header":"include/a.hpp","test":"tests/test_new.cpp"}。要求已有独立头文件和新测试路径，WSL g++，自动普通构建、UBSan 和至少 50 条隐藏用例。只需小改且本地可直接验证时优先直接做，避免委派成本超过实施。

worker_acceptance 用于可独立编译的 C++ 模块。按需调整命令，不手写矩阵，不把 acceptance.cpp 放入 tasks。其他语言去掉该字段。仅用可信检查命令。等待摘要，不盯日志，不重复开单。中断 --resume run-编号。只在重大歧义、方案变更、额度耗尽、无法解决或不可逆决策时上报。有 first_read 时先看生产差异及摘要，必要时查完整 review.patch 和 module-evidence.json，无 first_read 则查完整差异，在授权范围合入 candidate 并复测。长日志用 AH.cmd check 程序 参数。

自主巡检现有模块默认用 "harness":"native"、"inspect":true、"workers":["doubao-dsflash"]、"max_repairs":1，配 regression 和 --limit 5。只给范围、契约、公开命令、输出文件，勿提前指明缺陷。先确认原版全绿，随后独立 DS Flash 巡检会话只交付回归测试，旧版必须命中约定断言。如有独立兼容性用例，提供 compatibility_check 命令数组，按用例验证候选并用 exit_hints 返回脱敏故障类型，不只比较通过总数。另开 DS Flash 会话修复，冻结巡检测试，再次验证新旧版本并另开会话审查。NO_FINDING 表示未找到可证实问题，不代表模块无缺陷。仅返回一次摘要，终审优先看 review.patch，不能把阶段 Token 下降当成实际扣费降幅。

需要显式混用原生客户端时，native_roles 按 plan（巡检）、complex（修复）、review（独立审查）指定 worker，workers 也须包含相应 ID。wb-cn-native、wb-intl-native 是 WorkBuddy 本地 CLI，与 cn-deepseek、intl-deepseek 文本通道独立。两端尚未通过原生登录实测，不默认启用。仅在重新验证成功后分配工程任务。禁止绕过登录或借用其他客户端身份。

旧的文本输出路径可选 module=true。主模型定接口、反例和验收，工作模型负责实现与对应测试。提供 tasks、leader_plan、可信 check、private_inputs 和 repair_targets。旧文件必须标明 edit_ranges。每次最多两个输出，按依赖顺序传递实现，预留独立审查，累计两次截断终止。此模式尚未通过真实整单验收，不要扩大预算或反复派单。检查 module-evidence.json 和候选实际差异后再合入。大型模块先按接口拆小。

本地每批 1–12 个输出，默认总尝试 8 次，量力拆分，不自动加预算。已有文件默认精确替换，长文件用 edit_ranges 指定路径到起止行数组（从 1 开始，含两端），只回传所选段落。为可能失败的检查提供 repair_targets 和脱敏的验收约束。已有文件用 read_files 数组指定相对路径。已有测试同时列入 read_files 和 private_inputs，仅在本地检查，其他输入仅选允许外发的内容。check 在候选副本运行，只用可信命令，无系统隔离。若需受管授权，使用 managed=true 和 verify_cmd，禁止改道绕开授权。不要再启动高级模型规划。获准使用反重力时，简单后备用 Hydrogen，复杂后备用 Neon，只有明确需要的难题复核才用 Opus。
