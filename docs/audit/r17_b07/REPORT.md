# R17-B07 对抗性架构与正确性审计报告

- 审计对象：B01 `9551a9f`、B03 `3e909bc` / `7ebfe40`、A10-R3 `696563a`
- 组合验证基线：B01+B03 合并提交 `2c2b112`；另复核 B03-r2 `018d053` 与 A10-R4 `9a8a3aa` 的后续变化
- 工作方式：只读代码 + 独立 worktree + 跨进程 SQLite 实验 + 故障注入 + fake adapter / fake CLI；未调用真实 Provider，未修改真实授权，未 push，未修改公共业务实现
- 审计产物：`audit/r17_b07/` 下报告、复现脚本、回归测试

## 0. 结论摘要

本轮确认 10 项需要处理的问题，其中 4 项为高严重度：

1. B03 的隔离恢复只处理 `RUNNING` 步骤，`PENDING` 未完成工作仍可在隔离后被新调度器启动；`PlanRunner` 还会把 `RECOVERY_REQUIRED` 直接改回 `RUNNING`。
2. A10-R3 的“一次性吊销”可能实际未吊销（子目录运行、吊销异常、吊销返回失败），但记录仍写 `one_time_revoked=True` 且 `passed=True`。
3. 显式启动拒绝（适配器明确返回 `BLOCKED/FAILED`，未启动进程）仍会留下 `RESERVED` 配额：在 `7ebfe40`/`2c2b112` 中表现为 `UNCERTAIN`；在 `018d053` 中状态变成 `FAILED`，但 B03 的 lifecycle 查询把 `LAUNCHING` 排除在对账之外，配额仍未释放。
4. B01 的 `dispatch.py` 与 B03 的零 token 释放语义不一致：启动后认证失败（无 token）时 L01 配额已按 `release_zero_token` 释放，但日额度 `daily_auto_allow` 因 `launch_started=True` 不退款，造成两层预算口径分裂。

其余问题包括：Canary B 前置记录可伪造、`max_turns=1` 不是供应商请求/费用上限且 Canary 验收不校验模型匹配与请求数、lease-only 预检在崩溃后仍可再次启动且重复 provision 会重新武装、LIGHTWEIGHT owner 的 epoch 双 `None` 绕过、`task_id` 清洗碰撞导致 history/export 身份混用、Broker `data_root` 透传为隐式可选属性。

## 1. 审计环境与基线

- Python：3.14.0（本机唯一带 `cryptography==50.0.2` 的解释器；Python 3.12 缺该依赖会导致 N02 子进程在导入 `os_identity` 时失败，这是环境问题，不是 B01 代码缺陷）。
- 既有测试基线（使用独立测试数据根，`AGENTHUB_DATA_ROOT_MODE=test`）：
  - `tests.test_r17_b01_local`：4/4 通过
  - `tests.test_r17_b01_runtime`：13/13 通过
  - `tests.test_r17_b01_resources`：9/9 通过
  - `tests.test_b03_quota`：3/3 通过
  - `tests.test_b03_recovery`：5/5 通过
  - `tests.test_parallel_budget`：9/9 通过
  - `tests.test_r17_workbuddy_cn_canary`（A10-R3）：6/6 通过
- 既有测试全部通过，说明下列问题均位于测试未覆盖的边界/组合路径。

## 2. 问题清单（按严重性）

### F1（高）B03 隔离恢复不完整：`PENDING` 步骤未隔离，隔离计划可被新调度器继续执行

**证据**
- `engine/_orphan_recovery.py:22` 只读取 `stale_running_steps`；`:31-38` 只更新 `status='RUNNING'` 的步骤。
- 隔离后计划状态为 `RECOVERY_REQUIRED`，但 `PENDING` / `BLOCKED_BY_DEPENDENCY` 保持原状态。
- `engine/plan_runner.py:479` 在检查孤儿前先把计划状态写成 `RUNNING`；`:488` 只检查 `stale_running_steps`，隔离后已无 `RUNNING` 步骤，于是继续调度 `PENDING` 工作。
- `engine/plan_scheduler.py` 将 `UNCERTAIN` 视为永久未满足，但独立 `PENDING` 分支仍会执行。

**后果**
- “隔离所有未完成工作”的契约被破坏；新调度器可以在旧进程仍可能存活时继续执行同一计划的其它步骤。
- 旧进程的外部副作用没有取消/回收，隔离只阻止了旧进程写库，没有阻止新代继续运行未隔离的工作。

**最小复现**
```
python -B audit/r17_b07/repro_b03_quarantine_pending.py --repo <merge-worktree>
```
实测输出：
```
before {'a': 'RUNNING', 'b': 'PENDING'}
quarantined ['a']
after {'a': 'UNCERTAIN', 'b': 'PENDING'}
plan_status RECOVERY_REQUIRED
pending_step_b_after_quarantine RUNNING
executor_executed ['b']
```
（`018d053` 上结果相同。）

**建议修复方向**
- `quarantine_expired` 应把计划内所有未终态步骤（`PENDING`、`BLOCKED_BY_DEPENDENCY`、`RUNNING`）统一转为 `UNCERTAIN`，或新增计划级隔离标志并由 `PlanRunner` 在取得租约后拒绝执行 `RECOVERY_REQUIRED` 计划，直到人工 reconcile 清除标志。
- `PlanRunner._execute_locked` 在设置 `RUNNING` 前应检查 `plan.status == RECOVERY_REQUIRED` 并 fail-closed。

**回归测试**
`audit/r17_b07/tests/test_b03_audit.py::B03RecoveryRegressions.test_quarantine_covers_pending_unfinished_work`（当前失败）

---

### F2（高）A10-R3 一次性吊销可失败但记录仍宣称已吊销

**证据**
- `agenthub_workers/adapters/workbuddy_cn_canary.py:604-614`：`finally` 中 `owner_lease.revoke_lease(project_root or Path.cwd(), ...)` 的返回值被忽略；若 `revoke_lease` 抛异常，后续 `quota_policy` 归零也不会执行。
- `:634`：`one_time_revoked` 仅由 `not test_only and data_root is not None` 推导，不检查吊销结果。
- `:616-619`：`passed` 只检查任务状态和产物收集状态，不要求吊销成功。
- `agenthub_workers/owner_lease.py:175-186`：`revoke_lease` 按调用者传入的 `project_root` 精确匹配；预检允许 `project_root` 是租约根的子目录（`verify_active_lease` 用 `relative_to` 判断），但吊销时传子目录匹配不到租约根，`revoked=0`。

**后果**
- 租约仍在有效期内，但 Canary 记录写 `one_time_revoked=True`、`passed=True`，证据失真。
- 子目录运行是合法路径（预检通过），却绕过了一次性吊销；后续调用可在租约有效期内再次通过预检（若配额/日额度未被其它路径封住）。

**最小复现**
```
python -B audit/r17_b07/repro_a10_r3.py --repo <a10-r3-worktree> --case revoke_failure --case subdir_revoke
```
实测：
- 吊销返回失败：`passed=True, one_time_revoked=True, lease_still_active=True`
- 子目录运行：`preflight_ready=True, passed=True, one_time_revoked=True, lease_still_active_at_granted_root=True`

**建议修复方向**
- 预检/运行记录并绑定实际租约的 `lease_id` 与 `project_root`（来自 `verify_active_lease` 返回的 lease 记录），吊销按 `lease_id` 或租约记录的 `project_root` 执行，而不是按调用者 `project_root`。
- `finally` 必须异常隔离：无论 lease 吊销是否抛异常，都执行配额归零；`one_time_revoked` 只有在吊销返回 `revoked>0` 且配额归零写入验证成功后才为 True；`passed` 应要求 `one_time_revoked`。
- `revoke_lease` 应支持按 `lease_id` 精确吊销，并校验租约根与 cwd 的包含关系。

**回归测试**
`test_a10_audit.py::test_failed_revocation_is_not_reported_as_revoked`
`test_a10_audit.py::test_subdirectory_run_revokes_the_granted_lease`（当前均失败）

---

### F3（高）显式启动拒绝仍留下 `RESERVED` 配额（B03/B01 组合缺陷）

**证据**
- `l01/bridge.py:922-930`（`7ebfe40`/`2c2b112`）：只要 `adapter.start` 返回的不是 `STARTED/RUNNING`，包括适配器明确返回 `BLOCKED/FAILED`（base adapter 在 broker 拒绝/未启动时的确定返回），bridge 一律按 `UNCERTAIN` 处理，`launch_started=None`，不释放配额。
- `018d053` 把 bridge/authority 回退到 B01 行为：start 返回 `BLOCKED` 时结果变成 `FAILED/LAUNCH_BROKER_UNAVAILABLE`、`launch_started=False`，但 `gate.settle(status="UNCERTAIN", launched=False)` 后：
  - `l01/authority.py:244-252` 先 `quota.abort`，B03 lifecycle 在 `LAUNCHING` 阶段拒绝释放（`quota_state.py:674` 返回 `RECONCILE_REQUIRED`）；
  - 回退调用 `quota.reconcile_uncertain(reservation_id=...)`，而 `quota_state.py:568-574` 的查询只接受 `lifecycle.phase='UNCERTAIN'` 或无 lifecycle 行；此时 lifecycle 是 `LAUNCHING`，匹配 0 行，配额保持 `RESERVED`。
- 实测 `018d053` 上：`bridge_status=FAILED`、`launch_started=False`、`quota_settlement=None`、`bucket.reserved=1`、`reservations=[(1,'RESERVED')]`、`lifecycle=[(1,'LAUNCHING',None)]`。

**后果**
- 明确“未启动”的确定性失败（broker 拒绝、TTY 必需、策略拒绝等）永久占用配额，需要人工对账；重复尝试被阻塞。
- 与“已知不计费的认证失败仍可退款”的设计目标相反。

**最小复现**
```
python -B audit/r17_b07/repro_b03_start_blocked_stuck.py --repo <merge-worktree>
python -B audit/r17_b07/repro_b03_start_blocked_stuck.py --repo <b03-r2-worktree>
```
`2c2b112`：`UNCERTAIN / UNKNOWN_REQUIRES_RECONCILE / bucket.reserved=1 / lifecycle=UNCERTAIN`。
`018d053`：`FAILED / LAUNCH_BROKER_UNAVAILABLE / bucket.reserved=1 / lifecycle=LAUNCHING`。

**建议修复方向**
- 区分“显式未启动信封”和“启动回执丢失”：适配器返回 `BLOCKED/REJECTED/FAILED` 且没有 host launch fact 时，按 `launched=False` 结算，并把适配器 reason 传给 `gate.settle`（使其可走 `release_zero_token` 或释放路径）。
- B03 的 lifecycle 对账规则需与结算路径对齐：`LAUNCHING` 阶段若从未 `confirm_started`，应允许基于明确未启动证据释放；或 `reconcile_uncertain_reservations` 精确 ID 路径允许处理 `LAUNCHING` 且无 `STARTED` audit 的预留。
- 不要在 `authority.settle` 中忽略 `quota.abort/reconcile` 的返回；`quota_settlement` 应回传失败原因，避免上层误以为已结算。

**回归测试**
`test_b03_audit.py::StartAndRefundRegressions.test_explicit_start_refusal_does_not_leave_uncertain_reservation`（在 `2c2b112` 与 `018d053` 均失败）

---

### F4（高）B01 dispatch 与 B03 零 token 释放口径不一致，日额度不退款

**证据**
- 合并态（`2c2b112`/`018d053`）bridge 在启动后轮询到 `BLOCKED/UNAUTHENTICATED`、无 token 上报时返回：
  `status=BLOCKED, reason_code=UNAUTHENTICATED, launch_started=True`，`gate.settle` 走 `release_zero_token`，L01 配额桶已释放（`l01/authority.py:234-241`）。
- `agenthub_orchestration/dispatch.py:41-47` 的日额度退款条件：
  - `BLOCKED/REJECTED` 必须 `launch_started is False` 才退款；
  - `FAILED` 只在 `reason in ZERO_TOKEN ∪ {START_FAILED}` 且 `launch_started is not True` 时退款。
  因此上述结果 `launch_started=True`，日额度不退款。
- 合并提交 `2c2b112` 在 `agenthub_workers/provider_cli.py` 冲突中保留了 B01 版本（委托 `execute_owner_step`），丢弃了 B03 在 `provider_cli` 中的退款修复；B03 的零 token 语义只保留在 `authority/quota` 层，未同步到 `dispatch` 层。

**后果**
- 同一“无 token 认证失败”在 L01 配额层视为不计费并释放，在日自动额度层视为已计费，预算状态自相矛盾；日额度会被非计费失败耗尽。

**最小复现**
```
python -B audit/r17_b07/repro_b01_b03_refund_divergence.py --repo <merge-worktree>
python -B audit/r17_b07/repro_b01_b03_refund_divergence.py --repo <b03-r2-worktree>
```
实测：`result_status=BLOCKED, result_reason=UNAUTHENTICATED, launch_started=True, daily_refund_calls=0`。

**建议修复方向**
- 统一非计费判定：以 `gate.settle` 返回的 `quota_settlement.action == "release_zero_token"`（或等价 reason + total_tokens==0 + 无计费证据）作为日额度退款条件，不依赖 `launch_started`。
- 在合并冲突处理中把 B03 的退款规则迁移到 `dispatch.execute_owner_step`，而不是留在已不再调用的旧 `provider_cli` 代码块里。

**回归测试**
`test_b03_audit.py::StartAndRefundRegressions.test_zero_token_release_also_refunds_daily_debit`（当前失败）

---

### F5（高/中）Canary B 前置记录可伪造，无需 Canary A 真实通过

**证据**
- `workbuddy_cn_canary.py:80-88`：Canary B 只检查调用者传入的 `canary_a_record` 是 dict 且 `canary_kind == CANARY_A_KIND`、`passed is True`。
- `:436`/`:461`：该记录由调用参数直接透传，没有读取磁盘证据文件、签名校验、host_instance_id/data_root/model/approval_ref 绑定。

**后果**
- 任意调用方构造 `{"canary_kind":"canary_a_model_only","passed":True}` 即可通过 Canary B 资格门（仍受 host trust/lease/配额约束，但 Canary A 前置证明失效）。

**最小复现**
```
python -B audit/r17_b07/repro_a10_r3.py --repo <a10-r3-worktree> --case forged_prereq
```
实测：`ready_to_launch=True, blockers=[], canary_a_prerequisite_passed=True, canary_a_evidence_files=[]`。

**建议修复方向**
- Canary B 应加载并验证落盘的 Canary A 证据（签名的 record 文件），绑定 `host_instance_id`、`authority_key_id`、`data_root`、`work_dir`、`model`、`approval_ref`、时间戳/一次性标识；不接受调用方内存 dict 作为资格证明。
- 记录写入与读取使用同一签名/哈希链，验证失败 fail-closed。

**回归测试**
`test_a10_audit.py::test_canary_b_requires_authenticated_canary_a_evidence`（当前失败；A10-R4 仍失败）

---

### F6（中）`max_turns=1` 不是供应商请求/费用上限；Canary 验收也不校验模型匹配与真实请求数

**证据**
- `workbuddy_headless.py:395-399` 无条件追加 `--max-turns 1`；`--tools=` 在 model_only 模式禁用工具（`:381`）。
- 本机 WorkBuddy 5.13.1（CodeBuddy CLI）`--help` 明确写 `--max-turns <number> Limit the number of agentic turns`；CLI 内工具 schema 描述为 `Maximum number of agentic turns (API round-trips) before stopping`。它约束的是 agent 循环轮次，不是 HTTP 请求次数，也不覆盖重试/辅助一次性模型调用（如标题生成、auto-mode classifier、context summary 等 CLI 内部 one-time 调用）与网络层重试。
- CLI 结果构造中 `total_cost_usd` 被写死为 `0`（在 `dist/codebuddy-lite-wb.mjs` 的 result 构造处）；`num_turns` 由 `getActiveAgentOnlyHistory(t.history)?.length || 1` 计算，是历史长度，不是传输请求数。
- `workbuddy_usage.py:176` 的 `turns = len(by_turn)` 来自 `usage_update` 的 requestId 数；`workbuddy_cn_canary.py:400-403` 优先用 `credits.turns`，否则回退 `num_turns`，两者都不是独立计量的供应商请求数。
- `workbuddy_cn_canary.py:616-619` 的 `passed` 只要求 `task_status == RESULT_READY` 和产物收集 `RESULT_READY`，不要求 `model_matched`、`structured_output`、`actual_model_requests <= 1` 或费用/credits 可核验。

**实测**
```
python -B audit/r17_b07/repro_a10_r3.py --repo <a10-r3-worktree> --case maxturns --case no_model
```
- fake CLI 模拟 2 次供应商请求、仅返回 `num_turns=1`：`record_passed=True, actual_model_requests=1`。
- fake CLI 不报告模型：`reported_model=None, model_matched=False, passed=True, status=RESULT_READY`。

**结论**
- `max_turns=1` 只能限制 CLI 的 agentic turns，不能证明供应商请求次数为 1，更不能作为真实费用上限；Canary A 的“通过”目前也不能证明模型身份或请求数/费用。
- 应用轮次（`num_turns`/credits.turns）≠ HTTP 请求（重试、辅助调用、流式重连）≠ 真实费用（CLI `total_cost_usd` 恒 0，credits 为客户端上报，缺省 UNKNOWN）。

**建议修复方向**
- 在验收记录中明确区分：`agentic_turns`（客户端上报）、`provider_requests`（需要独立计数/计量，例如 broker 请求账本或 provider 侧 usage/credit 凭证）、`cost`（客户端上报或账单凭证，未知必须为 UNKNOWN）。
- `passed` 至少要求：`model_matched=True`、`structured_output=True`、`actual_model_requests` 为已知且不超过 1、费用/credits 状态可核验（不能把 CLI 的 `total_cost_usd=0` 当真实费用）；否则只能标记 `UNVERIFIED`。
- 对 Canary A 可考虑禁用一切可能触发辅助模型调用的路径（若 CLI 支持），或在验收中扣减/识别这些调用。

**回归测试**
`test_a10_audit.py::test_canary_a_requires_reported_model_match`
`test_a10_audit.py::test_actual_model_requests_not_inferred_from_num_turns`（当前失败；A10-R4 只把 `actual_model_requests` 改为 None，模型匹配仍不参与 `passed`）

---

### F7（中）一次性授权在崩溃/重复 provision 下不持久

**证据**
- `workbuddy_cn_canary.py:149-150`：`if not (lease_ok or trust_root_ok)`，仅有 owner lease 也可通过预检。
- `:560-568`：只有 `root_id` 存在时才 `consume_daily_budget`；lease-only 路径没有持久的一次性扣减。
- `:604-614`：吊销/归零只在 `finally` 中执行；进程崩溃（`os._exit`/断电）不执行，lease 仍有效，`quota_policy` 的 `execute` 仍为 1。
- `:244-290`：`provision_canary_sandbox` 每次调用都会 `grant_lease` 并 `add_trust_root`；`add_trust_root` 会替换同 `root_dir` 的旧根并生成新 `root_id`，日额度按 `root_id` 记账，因此重复 provision 同一路径会重置一次性闸门；旧 trust root 的永久授权也未清理。
- 实测：
  - lease-only + 子进程在 `run_task` 处 `os._exit(77)`：崩溃后 lease 仍 active，`execute=1`，预检仍 `ready_to_launch=True`。
  - 成功运行后再次 `provision_canary_sandbox` 同路径：`root_id`/`lease_id` 变化，预检重新 `ready_to_launch=True`。

**后果**
- 一次性 Canary 在崩溃窗口或重复 provision 后可被再次执行；永久 trust root 还会在日额度跨日重置后重新具备自动授权能力（Canary B 的 `allow_tier1_coding=True`）。

**最小复现**
```
python -B audit/r17_b07/repro_a10_r3.py --repo <a10-r3-worktree> --case lease_crash --case reprovision
```
实测：`lease_crash`: `child_exit=77, lease_active_after_crash=True, execute_budget_after_crash=1, preflight_after=True`；`reprovision`: `ready_after_reprovision=True, root_id_changed=True, lease_id_changed=True`。

**建议修复方向**
- 一次性闸门应要求 scoped trust root + 持久 consumed 标记（按 `data_root + work_dir + model` 绑定，启动前原子写入，失败也不回滚），并禁止 lease-only 作为一次性预检路径。
- 运行结束（含异常）删除本次 trust root 或将其改为一次性、不可跨日重置；按 `lease_id`/`root_id` 精确吊销。
- `provision_canary_sandbox` 对已使用的 `(data_root, work_dir)` 拒绝重新武装，或要求新的隔离目录。

**回归测试**
`test_a10_audit.py::test_lease_only_preflight_is_not_a_one_time_gate`（当前失败；A10-R4 仍存在 lease-only 路径，只是额外要求 policy 位于 data_root 内）

---

### F8（中）B01 LIGHTWEIGHT owner 的 epoch 双 `None` 绕过

**证据**
- `agenthub_orchestration/runtime.py:82-90`：`grant.current_epoch != task["authority"]["approval_epoch"]`；`HostAttempt.current_epoch` 默认 `None`，合同只要求 `FULL_GOVERNANCE` 的 `approval_epoch` 非空。
- `agenthub_orchestration/contracts.py:276-280` 仅对 `FULL_GOVERNANCE` 强制非空 epoch。
- 对 owner tier 的 `LIGHTWEIGHT_INVOKE`，两者都为 `None` 时比较通过，`dispatch` 被调用。

**后果**
- 若宿主集成未填 `current_epoch`（默认值就是 `None`），owner 执行失去 epoch 门控，可能执行过期/未绑定当前审批纪元的尝试。

**最小复现**
```
python -B audit/r17_b07/repro_b01_epoch_none.py --repo <b01-worktree>
```
实测：`task_approval_epoch=None, grant_current_epoch=None, dispatch_calls=1`。

**建议修复方向**
- 对非 `TEST_ONLY` 的 owner 执行（至少 `LIGHTWEIGHT_INVOKE`）要求 `approval_epoch` 与 `grant.current_epoch` 均为非空字符串且相等；任一为空即 `APPROVAL_EPOCH_REQUIRED` / `HOST_ATTEMPT_MISMATCH`。
- 可同时在 `validate_task_contract` 对 owner tier 的 `start` 要求非空 epoch。

**回归测试**
`test_b01_audit.py::test_lightweight_owner_requires_non_empty_epoch`（当前失败）

---

### F9（中）`task_id` 清洗碰撞导致 history/export 身份混用

**证据**
- `agenthub_workers/ids.py:8`：`ID_PATTERN` 允许 `/`。
- `l01/history.py:22-24`：`_safe_task_id` 把非 `[A-Za-z0-9._-]` 字符替换为 `_`，并截断到 120；`T/A` 与 `T_A` 都变成 `T_A`。
- `:41-48`：history 与 export 路径都使用 `_safe_task_id`，两个不同任务共享同一文件。
- `:134-138`：`export_task` 取共享文件最后一条作为 `latest`；`verify_export` 不校验每条 entry 的 `task_id` 与请求的 `task_id` 一致。

**后果**
- 两个合法且不同的任务互相污染历史；`export_task(project, "T_A")` 可能包含 `T/A` 的尝试；`verify_export` 的 `history_consistent` 仍可能为 True，产物/证据归属失真。

**最小复现**
```
python -B audit/r17_b07/repro_l01_history_collision.py --repo <b01-worktree>
```
实测：`same_history_path=True`，`entries_seen_by_T_A=[('T/A','R-A'),('T_A','R-B')]`，`export_attempt_count=2`，`history_consistent=True`。

**建议修复方向**
- 文件名使用完整 `task_id` 的 SHA-256（可加短可读前缀），不要用有损清洗作为唯一键；或收紧 `ID_PATTERN` 禁止 `/` 并处理超长 ID 碰撞。
- `read_history`/`export_task`/`verify_export` 应按精确 `task_id` 过滤，并校验每条 entry 的 `task_id` 与导出文档的 `task_id` 一致。

**回归测试**
`test_b01_audit.py::test_distinct_task_ids_do_not_share_history_or_export`（当前失败）

---

### F10（低/中，静态确认）Broker `data_root` 透传是隐式可选属性，缺失时静默回退默认数据根

**证据**
- `agenthub_workers/broker_port.py:272-282`：`broker_data_root = getattr(self.broker, "data_root", None)`，随后把 `None` 传给 `verify_active_lease` / `verify_broker_auto_allow`；`host_trust._resolve_data_root(None)` 会解析默认数据根。
- `client_integration/src/client_integration/broker_bridge.py:145`：`Task27HostBrokerBridge` 仅在 `LOCAL_TRUSTED_OWNER` trust_context 分支设置 `self.data_root`。
- 当前 Canary 真实路径的 `Task27HostBrokerBridge` 会设置该属性，因此现有测试通过；但任何自定义/包装 broker 缺少该属性时，会静默用默认数据根做租约/trust root/日额度判定，而不是 fail-closed。

**后果**
- 跨数据根授权判断：若默认数据根恰好有覆盖同 cwd/provider/model 的租约或 trust root，可能以错误根放行；若没有则表现为 TTY 拒绝（表面 fail-closed，但原因是错的）。

**建议修复方向**
- `HostLaunchBrokerPort` 构造时显式接收 `data_root`（或要求 broker 暴露已验证的 `data_root`/`trust_context`），缺失时拒绝 real-mode LOCAL_TRUSTED_OWNER 自动授权，不允许静默回退默认根。
- 校验 broker 的 `host_instance_id`/`authority_key_id` 与请求使用的 trust context 一致。

**验证状态**：代码路径静态确认；未构造跨根动态复现（当前真实路径 `Task27HostBrokerBridge` 已设置 `data_root`）。

## 3. Canary A `max_turns=1` 专题结论

| 维度 | 实际含义 | 证据 |
|---|---|---|
| 应用/Agent 轮次 | `--max-turns 1` 限制 CLI 的 agentic turns；CLI 结果 `num_turns` 由活动历史长度推导，可能为 1 即使内部发生多次请求 | WorkBuddy 5.13.1 `--help`；CLI 内 schema 描述；`workbuddy_headless.py:395-399`；CLI result 构造 |
| HTTP / 供应商请求 | 不受 `max_turns` 严格限制：网络重试、流式重连、CLI 内部 one-time 辅助模型调用（classifier/summary/title 等）可产生额外请求 | CLI 中存在 `runOneTimeWithOverrides(... maxTurns:1 ...)` 的辅助调用与 stream timeout retry 逻辑；Canary 只记录客户端上报 |
| 真实费用 | CLI result 的 `total_cost_usd` 在构造处硬编码为 `0`；`credits` 来自客户端 `usage_update`，缺失为 UNKNOWN；Canary 未校验费用/credits 可核验性 | CLI `dist/codebuddy-lite-wb.mjs` result 构造；`workbuddy_usage.py`；`workbuddy_cn_canary.py:370-420` |
| Canary 通过条件 | 仅要求任务 `RESULT_READY` 与产物收集 `RESULT_READY`；不要求模型匹配、请求数、费用 | `workbuddy_cn_canary.py:616-619` |

结论：`max_turns=1` 不能作为“供应商请求次数 ≤ 1”或“费用上限”的证据；Canary 记录中的 `actual_model_requests` 目前是客户端轮次推断值，`total_cost_usd` 可能是 CLI 硬编码的 0。需要独立的请求计数/计量证据，并在验收中显式校验模型匹配、结构化输出、请求数与费用状态。

## 4. 复现与回归测试运行记录

复现脚本（均返回 0，打印 JSON 证据）：
- `audit/r17_b07/repro_b03_quarantine_pending.py`
- `audit/r17_b07/repro_b03_start_blocked_stuck.py`
- `audit/r17_b07/repro_b01_b03_refund_divergence.py`
- `audit/r17_b07/repro_b01_epoch_none.py`
- `audit/r17_b07/repro_l01_history_collision.py`
- `audit/r17_b07/repro_a10_r3.py`（`--case` 可选全部或单项）

回归测试（预期在当前代码上失败，修复后应通过）：
- B01：`audit.r17_b07.tests.test_b01_audit`（2 failures）
- B03/合并：`audit.r17_b07.tests.test_b03_audit`（3 failures；在 `2c2b112` 与 `018d053` 均失败）
- A10-R3：`audit.r17_b07.tests.test_a10_audit`（6 failures；A10-R4 仍有多项失败）

运行示例（使用带 `cryptography` 的解释器）：
```
set PYTHONPATH=<audit-worktree>
python -B -m unittest audit.r17_b07.tests.test_b01_audit
set R17_B07_B03_REPO=<b03-r2-or-merge-worktree>
python -B -m unittest audit.r17_b07.tests.test_b03_audit
set R17_B07_A10_REPO=<a10-r3-worktree>
python -B -m unittest audit.r17_b07.tests.test_a10_audit
```

## 5. 未验证与边界

- 未调用真实 Provider；所有启动路径使用 fake adapter / fake CLI / 合成数据。
- A10 CLI 语义证据来自本机已安装的 WorkBuddy 5.13.1（CodeBuddy CLI）`--help` 与打包 JS 静态检索；未执行真实模型请求。不同 WorkBuddy/CodeBuddy 版本的 `--max-turns` 语义可能变化，需在目标版本上复核。
- B03 `_orphan_recovery.quarantine_expired` 当前只在测试中被调用（生产 PlanRunner 仍走自己的 `stale_running_steps` 分支）；F1 的组合效果按“supervisor 先调用 quarantine、随后新 PlanRunner 启动”的路径验证。
- F10 为静态代码路径确认，未构造跨数据根动态复现。
- 既有测试基线全部通过；新增回归测试当前为红（缺陷未修复），符合审计回归测试预期。
