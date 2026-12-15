# 状态映射（自适应层 ↔ V1.3 plan_store）

自适应层**不新建业务状态源**：所有节点状态、attempt、租约、预算都写在 V1.3 的 `plan_state.sqlite3`（`plans / plan_steps / plan_events`）。本文件说明两边状态如何一一对应，便于 V1.4 面板和运维对齐。

## 1. 节点（`plan_steps`）映射

| 自适应节点 | `task_type` | `execution_mode` / `route_level` | `launches_cap` | 依赖 | 由谁执行 |
| --- | --- | --- | --- | --- | --- |
| 编译检查 | `adaptive_build` | `LOCAL_DETERMINISTIC` / L0 | 0 | — | `LocalRunner.compile_all` |
| 基线全量测试 | `adaptive_test` | `LOCAL_DETERMINISTIC` / L0 | 0 | STEP-01 | `LocalRunner.run_tests` |
| 修复代码 | `adaptive_repair` | `CLI_ARTIFACT_WORKER` / L1 | 1 | — | agy（或脚本化 fixture） |
| 补回归测试 | `adaptive_new_test` | `CLI_ARTIFACT_WORKER` / L1 | 1 | — | agy（只允许新增一个测试） |
| 受影响测试 | `adaptive_verify` | `LOCAL_DETERMINISTIC` / L0 | 0 | 本轮修复节点 | `run_test_ids/run_test_files` + integrity 比对 |
| 全量回归 | `adaptive_regression` | `LOCAL_DETERMINISTIC` / L0 | 0 | verify | `run_tests` + integrity 比对 |

节点编号规则：`STEP-01/02` 固定为编译与基线测试，之后每轮动态注册 `STEP-03..`（修复 → 补测 → verify → regression），seq 单调递增。

## 2. 节点状态（复用 V1.3 枚举，未新增）

| 场景 | `plan_steps.status` | 关键字段 |
| --- | --- | --- |
| 已注册未开始 | `PENDING` | `launches_cap` |
| CAS 抢占成功 | `RUNNING` | `attempt_count` +1，`run_id`，fence(owner/epoch/attempt) |
| 编译/测试/修复成功 | `COMPLETED` | `artifact_path`、`checks_json`（diff 文件、executor） |
| 确定性失败（测试红、脚本补丁失败、客户端错误） | `FAILED` | `error_code`=失败 kind（`TEST_FAILURE`/`CLIENT_ERROR`/`REPAIR_NO_CHANGE`…）、`verdict` |
| 进程被杀 / 超时 / 无终态 | `UNCERTAIN` | `error_code=PROCESS_OUTCOME_UNKNOWN`，`launch_pid` 保留，预算不退还 |
| 依赖未满足 | `BLOCKED_BY_DEPENDENCY` | `error_code=DEPENDENCY_NOT_SATISFIED`，由 `plan_scheduler.mark_blocked` 写入 |
| 调度进程崩溃遗留 RUNNING | `UNCERTAIN` | `recover_stale_step`（"不复放"语义） |

## 3. 计划状态（`plans.status`）

| 自适应终态 | 触发条件 | 是否可继续 |
| --- | --- | --- |
| `RUNNING` | 进入主循环 | — |
| `COMPLETED` | 无剩余失败，且最后一轮被接受（或无失败） | 结束 |
| `PAUSED_RECONCILE` | 最新失败为 `UNCERTAIN` / `UNKNOWN` | `resume` 对账后新开节点 |
| `PAUSED_REPEATED_FAILURE` | 同签名轮次达到 `max_consecutive_same_signature` | 输出根因，人工决定 |
| `STOPPED_MAX_REPAIRS` | 已用轮次达到 `max_repairs` | 人工提高上限后重跑 |
| `STOPPED_TIMEOUT` | 墙钟超过 `max_wall_seconds` | 人工 |
| `STOPPED_BUDGET` | 计划级启动预算不足（`launches_remaining < 1`） | 人工追加预算 |
| `STOPPED_INTEGRITY` | 测试集被删/改/加 skip | 该轮已回滚，人工 |
| `STOPPED_TEST_QUALITY` | 新增回归测试在基线不为红 | 该轮已回滚，人工 |

判定优先级（`policy.evaluate`）：`STOPPED_TIMEOUT` → `STOPPED_MAX_REPAIRS` → `PAUSED_REPEATED_FAILURE` → `STOPPED_BUDGET`。

## 4. 失败确定性与动作映射

| `FailureSignal.certainty` | 来源 | 动作 |
| --- | --- | --- |
| `DETERMINISTIC` | 编译错误、测试失败、产物缺失、客户端错误、审查发现、无改动 | 生成修复任务，进入下一轮 |
| `UNKNOWN` | 进程没有退出码 | `PAUSED_RECONCILE`，禁止重放 |
| `UNCERTAIN` | 进程被 kill / 超时 | `PAUSED_RECONCILE`，预算保留，对账后再继续 |

`FailureSignal.kind`：`COMPILE_ERROR`、`TEST_FAILURE`、`BOUNDARY_MISSING`、`ARTIFACT_MISSING`、`NO_TESTS`、`CLIENT_ERROR`、`REVIEW_FINDING`、`REPAIR_NO_CHANGE`、`TEST_INTEGRITY_VIOLATION`。

## 5. 预算与启动映射（Launch Broker）

| 自适应动作 | V1.3 调用 | 账本变化 |
| --- | --- | --- |
| 修复节点开始 | `reserve_launch` | `launches_reserved` +1（受 `launches_cap` 与 `total_launches` 双重约束） |
| 即将 spawn | `record_launch_intent` | 记 `run_id` + intent |
| 允许启动 | `authorize_process_start` | 写授权事件 |
| 拿到 pid | `confirm_launch(pid, source, proof)` | reserved → used（不可退） |
| 脚本 fixture（未真正启动） | `release_launch(start_prevented=True)` | reserved → 0（不消耗预算） |
| 人工对账 | `reconcile_launch_budget(started, evidence, pid)` | 有预留则结算；无预留（已 confirm）只记录业务结果 |
| 不变量检查 | `budget_invariants` | 每次报告写入 `used / reserved / total` 与违规列表 |

预算字段口径：计划级 `total_launches` = `policy.max_model_launches`；每节点 `launches_cap` = 1（修复/补测），本地节点 0。`budget_report()["used"]` 只统计**真正 confirm 过的启动**，所以脚本化验收 `used=0`、真实模型验收 `used=1`。

## 6. 事件清单（`plan_events`）

| 事件 | 含义 |
| --- | --- |
| `ADAPTIVE_NODE_REGISTERED` | 动态新增节点（fenced INSERT，带 contract 哈希与 epoch） |
| `ADAPTIVE_ROUND_OPENED` | 新一轮开启：失败签名、来源节点、节点集合、恢复点路径、任务列表 |
| `ADAPTIVE_ROUND_ACCEPTED` | 本轮修复通过受影响测试 + 全量回归 + 测试集完整性 |
| `ADAPTIVE_ROLLBACK` | 本轮未通过，已整轮回滚（含原因与恢复点） |
| `ADAPTIVE_UNCERTAIN_DISPOSITION` | 人工对账结果（`replay=false`） |
| `ADAPTIVE_FINALIZED` | 终态落库前的事件快照（状态、原因、轮次、预算） |

## 7. 与 V1.4 的状态对齐

- V1.4 面板读 `plans.status` 即可得到 TASK42 的终态；
- 需要细节时读 `steps/<STEP>.json`（`signal`、`diff`、`model_result`）与 `rounds/RND-NN/`；
- `v14_adaptive.py::plan_repairs` 对 `UNCERTAIN/UNKNOWN/预算耗尽` 的步骤**不生成修复提案**，与本文第 4 节一致。
