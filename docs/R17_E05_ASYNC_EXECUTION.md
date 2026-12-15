# R17 E05 · 持久化异步多 Agent 执行

E05 把“Leader 提出目标、拆成多个 Worker 任务、派单后继续工作、任务跨会话可查可验收”接进现有
N02 + Engine 账本，而不是新建一套调度器。一个异步作业就是：

- **一条 N02 task**（`task_id` 同时是 `job_id`）：承载意图、审批、生命周期和产物投影；
- **一张 Engine plan**（`plan_id = P-<task_id>`）：承载 1–4 个 unit、依赖、预算、启动 attempt 和
  `launch` 事实；
- **不可变 admission**：`plan_events.ASYNC_ADMITTED` 保存本次作业的完整 unit 清单，其摘要就是
  plan fingerprint；
- **执行者**：仍然是唯一一个 `engine/execution_supervisor.py`，通过
  `host_broker_wiring.local_test_port(..., request_builder=async_execution.request_for)` 复用
  `launch_port.BrokerPort` / Host Broker / Job Object。没有第二套调度循环、账本或后台任务数据库。

`N02 Task Center`、`Engine Plan Store`、`execution_supervisor`、`launch_port`、
`WorkerExecutor`、`Host Broker`、N02 approval/epoch gate 均原样复用。E02/E03/E04 的国内执行资源、
测试宿主、权威授权与用量模块没有在这里重复实现。

## 1. V4 作业声明

新增 `agenthub.n02.task-draft/4`（`src/n02/async_protocol.py`）：

```json
{
  "schema": "agenthub.n02.task-draft/4",
  "task_id": "N02-ASYNC-1A2B3C4D",
  "project_id": "demo",
  "goal": "并行完成两个子任务",
  "async": {
    "schema": "agenthub.async-job/1",
    "execution_tier": "SYNTHETIC",
    "deadline_seconds": 600,
    "max_launches": 2,
    "units": [
      {
        "unit_id": "u1",
        "worker": "synthetic",
        "model": "synthetic/echo-v1",
        "prompt": "生成第一份结果",
        "inputs": ["requirements.md"],
        "expected_artifacts": ["result.json"],
        "timeout_seconds": 120,
        "depends_on": [],
        "runner_mode": "ok"
      }
    ]
  },
  "idempotency_key": "leader-job-0001"
}
```

规则：

- 1–4 个 unit；`unit_id` 在 job 内唯一；`depends_on` 只能引用更早的 unit；
- 每个 unit 的 `inputs` 在提交时被复制到
  `<data_root>/async_jobs/<job_id>/inputs/<unit_id>/` 并逐字节校验 SHA-256；
- `allowed_files`、`expected_artifacts`、`budget`、`required_capabilities` 全部由 unit 派生，
  调用方不能二次声明；
- `max_launches` 是 Engine plan 的总启动预算，默认等于 unit 数；小于 unit 数时，后面的 unit 会以
  `PLAN_BUDGET_EXHAUSTED` 结束，用于验证多 Worker 预算竞争；
- `SYNTHETIC` 只允许 `worker=synthetic`；`OWNER_ONLINE` 不允许 synthetic worker；
- V4 的 `content_of` 排除 wall-clock `expires_at`，执行时限绑定在 `deadline_seconds`，因此秒级
  幂等重试仍是同一内容哈希。

## 2. 提交流程与幂等

`AsyncJobService.submit()`（`src/agenthub_orchestration/async_jobs.py`）的顺序是固定的：

1. `async_protocol.normalize()` 校验并派生 payload；
2. 角色/父任务校验（见 §7）；
3. `SYNTHETIC` 门或 `OWNER_ONLINE` 门（见 §3）；
4. 按 `idempotency_key` 查重：同内容返回原 job 且 `duplicate=true`，不同内容返回
   `IDEMPOTENCY_CONFLICT`；
5. 写 `draft.json`（临时文件写完后用 hard link 原子发布；并发失败者只复核已发布字节，
   不覆盖正在被读取的文件）；
6. `TaskStore.receive()` 写 N02 task；
7. `_snapshot_inputs()` 复制输入快照；
8. `register_plan()` 注册 Engine plan 并写 `ASYNC_ADMITTED`；
9. 对 `SYNTHETIC` 生成受 epoch 绑定的合成 approval（`synthetic-async-host`）；
10. 返回 `QUEUED`。此时还没有任何进程启动。

幂等重入的每一步都可重复：plan 注册是 `_register_plan_locked` 的 CAS/合同校验，admission
只在缺失时写入，approval 只在 `RECEIVED` 时发生。N02 的 `content_sha256` 是最后一道内容去重门，
同一请求即使换 `task_id`/`idempotency_key` 也不会产生第二条执行。

## 3. 执行层级与在线阻塞

| tier | 条件 | 行为 |
|---|---|---|
| `SYNTHETIC` | `AGENTHUB_ASYNC_EXECUTION=synthetic`、`AGENTHUB_DATA_ROOT_MODE=test`、无 `AGENTHUB_DATA_DIR` | 完整进程/账本/产物链路，零模型请求 |
| `OWNER_ONLINE` | 默认 | `ONLINE_EXECUTION_BLOCKED` + 六项 blocker，不创建 task |
| `OWNER_ONLINE` | `AGENTHUB_ONLINE_ADMISSION=module:function` 返回 `{"ok": true}` | 交给 E02/E04 的生产适配器；本仓库不实现 |

六项 blocker（固定顺序、稳定字符串）：

```
AUTHORITY_GRANT_CHANNEL_NOT_DEPLOYED
EXECUTOR_TOKEN_PROVIDER_NOT_DEPLOYED
DISPATCH_CHANNEL_NOT_DEPLOYED
SERVICE_IDENTITY_NOT_INSTALLED
HOST_ISOLATION_NOT_VERIFIED
COST_AUTHORITY_NOT_PROVISIONED
```

没有生产身份、费用或宿主隔离证据时，在线模型任务保持 `BLOCKED`；合成链路仍然完整可执行、可验收。

## 4. 监管器执行

`execution_supervisor.py` 新增：

- `execute_step(...)`：B06 `execute()` 的泛化版本，增加 `step_id`、`cancel_event`、
  `permit_event`、`terminal_event`、`settle` 回调；`execute()` 保持原默认参数，B06 行为不变。
- `sweep_async(...)`：只扫描带 `ASYNC_ADMITTED` 的 plan；先隔离过期租约，再认领一个 plan，
  按依赖 wave 执行：同一 wave 的独立 unit 用真实子进程并发执行，依赖 unit 等上一 wave 完成；
  每个线程使用自己的 SQLite 连接，Host Broker 调用经 `LockedPort` 串行化。
- CLI：`python -m engine.execution_supervisor async-once|async-serve --root ... --plans ... --n02-config ... --lease ...`。

一次 unit 启动仍然走 B06/D04 的账本顺序：`try_start_step → reserve_launch → record_launch_intent
→ port.prepare → LAUNCH_PREPARED → consume permit → port.start → confirm_launch → poll →
finish`。差别只在：

- `step_id` 是 unit_id，不是固定 `fixture`；
- 取消事件是 `ASYNC_CANCEL_REQUESTED`，permit 是 `ASYNC_GATE_CONSUMED`，终态是
  `ASYNC_UNIT_TERMINAL`；
- 进程结束后的 `settle` 回调由 `async_execution.settle()` 重新读取
  `result.json` 和 `outputs/<rel>`，逐字节重算 SHA-256，绝不信任 Worker 自报的哈希；
- 每个 unit 的结果写成 `ASYNC_UNIT_RESULT`，所有 unit 都终态后
  `async_execution.finalize_job()` 写 `job_result.json`、`ASYNC_TERMINAL`，再投影到 N02。

`sweep_async` 在认领 plan 后先调用 `async_execution.begin_job()`：重新执行
`approval.check_executable`（epoch → state → 重读 draft/内容哈希 → approval binding/expiry），
通过后才 `TaskStore.begin_execution(APPROVED → RUNNING, epoch_token=...)`。监管器不复用提交进程的
内存状态，也不信任提交回执。

## 5. 状态投影

N02 状态机保持原样，公共状态是投影，不是第二套状态机：

| N02 task | plan / unit | 公共状态 |
|---|---|---|
| `RECEIVED` / `APPROVED` | plan 未启动 | `QUEUED` |
| `RUNNING` | 有 unit `RUNNING` | `RUNNING` |
| `SUCCEEDED` | 全部 unit `COMPLETED` | `COMPLETED` |
| `FAILED` + `result_status=CANCELLED` | `CANCELLED` | `CANCELLED` |
| `FAILED` + `result_status=TIMEOUT` | `TIMEOUT` | `TIMEOUT` |
| `FAILED` + `result_status=BLOCKED` | `BLOCKED` | `BLOCKED` |
| `FAILED` 其他 | `FAILED` | `FAILED` |
| `UNCERTAIN` | `UNCERTAIN` / `RECOVERY_REQUIRED` | `UNCERTAIN` |
| `INVALIDATED` | admission 被拒 | `BLOCKED` |
| `REJECTED` | 取消且未启动 | `CANCELLED` |

`status()` 同时返回：`units[]`、`terminal`、`terminal_evidence`、`artifacts[]`、
`cancel_requested`、`deadline_at/expired`、`reconciliation`、`usage`。
`process_exited` / `active_processes` 只报告端口实际测量到的字段，不用 PID 猜测。

## 6. 取消、超时、UNCERTAIN 与对账

**取消**是意图先落账：

- `RECEIVED/APPROVED`：`TaskStore.reject` + plan `CANCELLED`，终态证据
  `started_units=0`、`all_trees_empty=true`；
- `RUNNING`：写 `async_cancel_requested` + `ASYNC_CANCEL_REQUESTED`，公共状态仍是 `RUNNING`；
  监管器在下一个轮询点调用 `port.cancel(prepared, "CANCELLED")`，只有 `tree_empty=true` 才写
  `CANCELLED`；否则写 `UNKNOWN`，绝不把“已请求”当成“已终止”。

**超时**由端口/宿主权威判定（Broker `enforces_timeout=True`），监管器只保留 +3 秒看门狗；
触发看门狗但宿主未记录超时时写 `UNKNOWN`，不伪造 `TIMEOUT`。job 级 `deadline_seconds` 也会
约束执行：监管器在每个 unit 启动前检查剩余时间，并把 `min(unit timeout, remaining job time)`
作为该次 attempt 的 timeout；deadline 已过时未启动的 unit 记为
`TIMEOUT/JOB_DEADLINE_EXCEEDED`，不启动进程。N02 没有 `TIMEOUT` 状态，因此
`finalize_job` 用 `FAILED + result.status=TIMEOUT` 记录，公共状态投影为 `TIMEOUT`。

**UNCERTAIN**：监管器租约过期后，`quarantine_expired` 把 RUNNING step 置 `UNCERTAIN`、未启动
step 置 `BLOCKED`、plan 置 `RECOVERY_REQUIRED`；`finalize_job` 把 task 置 `UNCERTAIN`。
`verify` 不通过，`collect` 拒绝，`reconcile` 只返回：

```json
{"resolution": "HELD", "replay": "FORBIDDEN",
 "fenced_steps": ["..."], "plan_state": "RECOVERY_REQUIRED"}
```

`reconcile` 不退预算、不重启进程、不把旧结果当新结果。要重新执行只能 `rework` 创建**新 job**，
旧产物永远不会被复用。

## 7. 会话断开与跨会话

`disconnect(job_id, session_id=...)` 只记录 detach：

```json
{"detached": true, "continues": true, "role": "LEADER",
 "replay_allowed": false, "job_id": "N02-ASYNC-..."}
```

执行由独立监管器继续，不依赖 Leader 的 MCP 进程存活。`status/list/collect/verify` 只读同一
N02 ledger 和 plan DB，因此新会话（新的 `AGENTHUB_JOB_SESSION`）可以直接查询、收集、验收同一
job。`list` 的过滤维度是 `project_id`/`state`，不按 session 隔离。

## 8. 递归防护与工作区隔离

- `WORKER` 角色只能提交 **1 个 leaf unit**、`depth=1`、且该 unit 无 `depends_on`；
- 根任务、多个 unit、`depth>=2` 均返回 `WORKER_RECURSION_FORBIDDEN` / `JOB_DEPTH_EXCEEDED`；
- `AGENTHUB_JOB_PARENT` 必须与声明 `parent_job_id` 一致，否则 `PARENT_BINDING_MISMATCH`；
- 父任务必须是同项目的 async job，且处于 `RUNNING`/`SUCCEEDED`。

工作区：

```
<data_root>/async_jobs/<job_id>/draft.json
<data_root>/async_jobs/<job_id>/inputs/<unit_id>/...
<data_root>/async_jobs/<job_id>/units/<unit_id>/outputs/...
<data_root>/async_jobs/<job_id>/job_result.json

<data_root>/broker/work/jobs/<job_id>/<unit_id>/<run_id>/request.json
<data_root>/broker/work/jobs/<job_id>/<unit_id>/<run_id>/inputs/...
<data_root>/broker/work/jobs/<job_id>/<unit_id>/<run_id>/outputs/...
```

每次 attempt 使用独立 `<run_id>` 目录；`local_test_port` 的 `workspace_roots` 只允许
`<root>/broker/work/`，所有 `cwd`/`request.json` 都在其中。产物路径拒绝绝对路径、`.`、`..` 和
symlink；最终复制到 `async_jobs/.../units/.../outputs/` 后再次重算哈希。

## 9. 双 MCP 入口

`src/agenthub_orchestration/mcp_jobs.py` 是唯一实现；Controller 与 Worker 只是前缀/默认角色不同：

| 入口 | 前缀 | 默认角色 | legacy |
|---|---|---|---|
| Controller MCP | `agenthub_job_` | `LEADER` | 保留 `task_id` 确定性提交 |
| Worker MCP | `ah_job_` | `WORKER` | 无 |

九个操作语义完全一致：

`submit`, `status`, `list`, `collect`, `verify`, `cancel`, `reconcile`, `rework`, `disconnect`

环境变量（由可信宿主设置，不是工具参数）：

```
AGENTHUB_N02_CONFIG        N02 config 绝对路径
AGENTHUB_JOB_MODE          local | queued
AGENTHUB_JOB_CALLER        调用者身份
AGENTHUB_JOB_ROLE          LEADER | WORKER | SUPERVISOR
AGENTHUB_JOB_SESSION       稳定会话 id
AGENTHUB_JOB_PARENT        绑定到本进程的父 job
AGENTHUB_JOB_DATA_ROOT     可选，测试/受控宿主显式绑定 data root
AGENTHUB_ASYNC_EXECUTION   synthetic 才允许合成层
AGENTHUB_ONLINE_ADMISSION  可选 module:function（E04 权威适配器）
```

`tools/list` 同时暴露九组工具；`tools/call` 都走 `mcp_jobs.call()`，返回同一份
`structuredContent`（`state`、`plan_id`、`units[]`、`terminal_evidence`、`usage`）。

## 10. 预算与并发

- plan 的 `total_launches` 来自 `max_launches`；每个 unit 的 `launches_cap=1`；
- `reserve_launch` 是唯一预算扣减点，超预算抛 `PlanBudgetExhausted`，监管器把该 unit 写成
  `BLOCKED/PLAN_BUDGET_EXHAUSTED`，不启动进程；并行 wave 先按 unit 顺序做额度预分配，
  再由每个线程的 CAS 做最终保护，避免线程调度顺序改变预算归属；
- 两个监管器同时扫同一 plan 时，`acquire_plan_lease` + `try_start_step` CAS 只允许一个执行；
  另一个返回 `worked=false`；
- 两个提交者同时提交同一内容时，N02 `BEGIN IMMEDIATE` 的四道去重门 + 原子 draft 写入只留一条
  task 行。

## 11. 复跑

```powershell
$python = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
$env:PYTHONPATH = "src;."
& $python -m unittest tests.test_e05_async_execution -v
& $python -m unittest tests.test_a12_cross_layer_acceptance -v
& $python -m unittest tests.test_b03_r2_runtime tests.test_b06_supervisor tests.test_d04_runtime_supervisor
```

监管器手工入口：

```powershell
$env:AGENTHUB_DATA_ROOT_MODE = 'test'
Remove-Item Env:AGENTHUB_DATA_DIR -ErrorAction SilentlyContinue
& $python -m engine.execution_supervisor async-once `
    --root <isolated-root> `
    --plans <isolated-root>\var\async_jobs\plans.sqlite3 `
    --n02-config <isolated-root>\config.json `
    --lease 3
```

## 12. 测试证据

`tests/test_e05_async_execution.py`（20 项）使用真实子进程、真实 `jsonrpc` stdio 和真实
Host Broker 本地 profile：

| 测试 | 覆盖 |
|---|---|
| `test_submit_idempotent_cross_session_collect_verify` | 幂等提交、跨会话查询、collect/verify、完成后重复提交 |
| `test_explicit_expiry_is_bound_but_does_not_change_content` | 显式 expiry 绑定审批但不改变内容哈希 |
| `test_concurrent_idempotent_submit_uses_one_ledger_row` | 并发提交只留一条 task |
| `test_parallel_units_budget_competition` | 2 unit / `max_launches=1` 预算竞争 |
| `test_independent_units_run_concurrently` | 两个独立 sleep unit 真实并发（5s 而非 10s） |
| `test_dependencies_run_in_order_and_skip_after_failure` | 依赖拓扑顺序；上游失败后下游 SKIPPED |
| `test_two_supervisors_compete_for_one_job` | 两个监管器进程抢同一 plan，仅一个启动 |
| `test_queued_cancel_has_no_process_evidence_claim` | 未启动取消，`started_units=0` |
| `test_running_cancel_is_intent_then_termination_evidence` | 运行中取消意图 + tree_empty 终止证据 |
| `test_timeout_is_terminal_and_never_replayed` | 超时终态、复跑不重放 |
| `test_job_deadline_bounds_a_long_unit` | job deadline 截断长 unit，终态 TIMEOUT |
| `test_artifact_faults_are_rehashed_and_refused` | partial/mismatch/fail/crash 四类故障 |
| `test_supervisor_crash_recovery_is_uncertain_and_held` | 杀监管器 → UNCERTAIN → reconcile HELD |
| `test_worker_recursion_and_parent_binding` | Worker 递归/深度/父绑定拒绝 |
| `test_online_execution_is_blocked_with_six_blockers` | 在线执行 BLOCKED + 六项 blocker |
| `test_rework_creates_new_job_never_reuses_old_artifacts` | 返工必须新 job |
| `test_disconnect_keeps_execution_and_is_queryable` | 断开后继续执行、可查询 |
| `test_workspace_isolation_and_relative_artifacts` | 两 job 同产物名不串目录、无 symlink |
| `test_adapter_entry_parity_for_submit_and_status` | 两个适配器同 job、同状态 |
| `test_worker_mcp_stdio_and_controller_status_parity` | 真实 Worker/Controller MCP stdio 对同一 job 的状态一致 |

A12 契约 `b03.async_submit`、`b03.session_disconnect`、`mcp.entry_parity` 已从 `PENDING`
改为 `AVAILABLE`，A12-013/014 执行真实断言，不再 `skipTest`。

本次实际执行记录（CPython 3.12.10，Windows 本地真实进程）：

```
python -m unittest tests.test_e05_async_execution
Ran 20 tests in 39.278s
OK

python -m unittest tests.test_b03_r2_runtime tests.test_b06_supervisor \
  tests.test_d04_runtime_supervisor tests.test_e05_async_execution \
  tests.test_a12_cross_layer_acceptance
Ran 67 tests in 71.232s
OK (skipped=3)

python -m py_compile <changed modules>
PY_COMPILE_OK
```

## 13. 未启用项

- `OWNER_ONLINE` 的真实国内 Agent 执行保持 `BLOCKED`；需要 E02 执行资源、E03 测试宿主、E04
  权威授权/用量适配器同时就绪。
- `AGENTHUB_ONLINE_ADMISSION` 只定义适配器入口，本仓库不提供生产实现。
- 生产 Host Broker 服务安装、真实用户数据修改、真实模型调用、push 均未执行。
- 产品若要求 `TIMEOUT` 成为 N02 原生状态，需要单独修改 N02 状态机；当前用
  `FAILED + result.status=TIMEOUT` 的既有兼容投影，未扩大共享状态机。