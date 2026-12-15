# R17-C01 — Recovery Quarantine Correctness

基线：`8fac812`（B06 `r17/b06-supervisor`）。审计来源：`r17-b07-audit@9d148d9` 的 REPORT.md F1 与复现脚本。分支：`r17/c01-recovery-quarantine`，独立 worktree。

## 解决的问题（F1）

隔离只把 `RUNNING` 步骤改成 `UNCERTAIN`，`PENDING` 未被隔离；新执行者取到新租约后 `PlanRunner` 先把计划写回 `RUNNING`，再调度 PENDING 步骤。跨进程实测（基线）：`pending_step_b_after_quarantine=RUNNING`、`executor_executed=['b']`。

## 修复设计（复用现有状态机，不新增账本）

计划级：`RECOVERY_REQUIRED` 从显示状态升级为** durable 执行闸门**。任何执行者在隔离期间取到新 epoch 租约后，都不能把计划写回 `RUNNING`、也不能认领任何步骤。

步骤级：隔离事务在同一 `BEGIN IMMEDIATE` 内完成：

- `RUNNING -> UNCERTAIN`（可能有外部副作用，禁止重放，保留预算未结算）；
- `PENDING / BLOCKED_BY_DEPENDENCY -> BLOCKED`，`error_code=PLAN_QUARANTINED_UNSTARTED`，清空 start_token/attempt/owner/launch 字段（从未启动，可人工恢复）。

人工恢复：`clear_quarantine(by, reason)` 是唯一解除闸门路径；存在 RUNNING 步骤或未结算预算时拒绝；只把带 `PLAN_QUARANTINED_UNSTARTED` 标记的 BLOCKED 步骤恢复为 PENDING，`UNCERTAIN` 步骤保持不重放。

## 改动文件

- `engine/plan_store.py`
  - 新增 `QUARANTINED_PLAN_STATUS`、`QUARANTINE_UNSTARTED_ERROR`、`is_plan_quarantined`、`PlanQuarantined`。
  - `begin_running`：原子 `VALIDATED -> RUNNING`，遇隔离拒绝，关闭读状态/写 RUNNING 的竞态窗口。
  - `try_start_step`：最低层 CAS 闸门，隔离计划的任何步骤一律拒绝认领。
  - `set_plan_status`：纵深防御，scheduler 不得将隔离计划写回 RUNNING（覆盖 B06 supervisor 直接调用路径）。
- `engine/_orphan_recovery.py`
  - `quarantine_expired`：隔离全部未终态步骤，写审计事件。
  - `clear_quarantine`：人工 reconcile 解除闸门并只恢复未启动步骤。
- `engine/plan_runner.py`
  - `_execute_locked` 用 `begin_running`；隔离时 fail-closed 返回 `RECOVERY_REQUIRED/PLAN_QUARANTINED`。
  - 新增 `clear_quarantine()` 公开入口。
- `engine/dispatcher.py`
  - 新增 `plan clear-quarantine --by --reason` CLI。
- 新增测试/复现：
  - `tests/test_c01_recovery_quarantine.py`（9 项）
  - `audit/r17_c01/repro_c01_new_executor_blocked.py`（跨进程）

## 实际验证（CPython 3.12.10，Windows）

| 验证 | 结果 |
|---|---|
| B07 原始复现 `repro_b03_quarantine_pending.py` | 修复前 `b=RUNNING, executed=['b']`；修复后 `b=BLOCKED`，start 抛 `StepCasConflict`，`executed=[]` |
| B07 回归 `test_quarantine_covers_pending_unfinished_work` | 修复前 FAIL → 修复后 OK |
| 跨进程新执行者 `repro_c01_new_executor_blocked.py` | PASS：新租约 epoch=3 仍 `RECOVERY_REQUIRED/PLAN_QUARANTINED`，零执行，状态未回写 |
| C01 专项 9 项（含隔离原子性崩溃注入、并发 reaper、取消不复活、未结算预算拒绝恢复、人工恢复） | 9/9 OK |
| `tests.test_b03_recovery` / `test_b03_quota` | 5/5、3/3 OK |
| `tests.test_b06_supervisor` / `test_b06_mcp` | 11/11、2/2 OK（含真实服务 kill/restart、跨进程孤儿恢复） |
| `test_final_core_safety` / `test_production_dispatch` / `test_acceptance_runner` / `test_offline_runner` / `test_parallel_dispatch`（隔离数据根） | 全 OK |
| 合计 C01+B03+B06 回归矩阵 | 30/30 OK |

所有验证均为合成夹具与跨进程 SQLite；无真实 Provider、无真实用户数据、未 push。

## 并发与恢复语义

- 并发恢复：两个 reaper 竞争同一 epoch，`BEGIN IMMEDIATE` 保证只有一个成功隔离；失败者幂等返回 `[]`，不重复 bump epoch、不重复写事件。
- 旧执行者：所有 step 写路径绑定 epoch+attempt，隔离后 epoch+1，旧 worker 写触发 `FenceViolation`。
- 重复领取：隔离后新 epoch 租约的 `try_start_step` 仍被计划闸门拒绝，重复领取不成立。
- 取消：`CANCEL_REQUESTED` 事件不会把隔离步骤恢复为可运行。
- 人工 reconcile：`clear_quarantine` 要求 by/reason、无 RUNNING、无未结算预算；UNCERTAIN 步骤不重放；恢复后计划回到 `VALIDATED`，可再次取租约执行。

## 剩余风险

1. `is_plan_quarantined` 为只读辅助函数，未在热路径使用；实际闸门在 `begin_running`/`try_start_step`/`set_plan_status`，无需调用方配合。
2. 隔离依赖 B06 supervisor 在发现租约过期时调用 `quarantine_expired`。若某宿主永远不启动 supervisor，计划会停留在 `RECOVERY_REQUIRED`（fail-closed，安全但需人工介入）。这是刻意的保守取舍。
3. `upstream/adaptive_execution` 也调用 `try_start_step`（底层闸门同样覆盖），但其自身的计划状态预检查未接入 `begin_running`；该适配器不在本任务范围，未修改。闸门仍能阻止隔离计划被其认领步骤。
4. `clear_quarantine` 依赖调用者提供可信 by/reason 字符串，与现有 `recover_stale_step`/`reconcile_launch_budget` 的人工操作信任级别一致；未新增身份签名（范围外）。

## 回滚

本分支仅新增提交于 `8fac812` 之上；回滚可用 `git revert <c01-commits>`，或 `git reset --hard 8fac812`。未改动任何公共业务分支、安装目录或真实数据。
