# R17-D02 事务状态与结算口径

本文件描述修复后的三层事务模型：L01 预约生命周期、B01 日执行次数 debit、供应商用量/费用观测。
三层各自持久化、各自幂等；任何一层都不能用另一层的“缺失记录”反推事实。

## 1. L01 预约生命周期

`reservation_lifecycle.phase` 的合法迁移（`tools/engineering_ops/quota_state.py::_launch_phase`）：

```mermaid
stateDiagram-v2
    [*] --> RESERVED: reserve()\nL01 扣 reserved +1
    RESERVED --> LAUNCHING: begin_launch()\n发送前落盘
    LAUNCHING --> STARTED: confirm_started()\nHost fact 已验证
    LAUNCHING --> UNCERTAIN: 启动回执丢失 / Broker 异常
    STARTED --> UNCERTAIN: poll 超时 / 结果未知

    RESERVED --> SETTLED_RELEASED: release_not_started()\n明确未启动 + 无 STARTED audit
    LAUNCHING --> SETTLED_RELEASED: release_not_started()\n明确未启动 + 无 STARTED audit
    UNCERTAIN --> SETTLED_RELEASED: reconcile(released)\n人工证据 + 无 STARTED audit

    RESERVED --> SETTLED_COMMITTED: consume()
    LAUNCHING --> SETTLED_COMMITTED: consume()\n启动未验证但按已启动计费
    STARTED --> SETTLED_COMMITTED: consume()
    UNCERTAIN --> SETTLED_COMMITTED: consume()\n供应商可能已计费，保守提交

    RESERVED --> SETTLED_RELEASED: release_zero_token()\n仅白名单 reason + 零 token + 零费用
    STARTED --> SETTLED_RELEASED: release_zero_token()\n预推理鉴权失败
    UNCERTAIN --> SETTLED_RELEASED: release_zero_token()\n预推理鉴权失败
```

图中 `SETTLED_RELEASED` / `SETTLED_COMMITTED` 是 `reservation_lifecycle.phase='SETTLED'` 的两种
`outcome` 归类，不是新的 phase 值。真实 phase 只有 `RESERVED`、`LAUNCHING`、`STARTED`、
`UNCERTAIN`、`SETTLED`。

### 1.1 释放守卫

`release_not_started` / `resolve(not_started)` 必须同时满足：

1. 预约状态为 `RESERVED`；
2. `reservation_lifecycle.phase` 为 `NULL`、`LAUNCHING` 或 `UNCERTAIN`；
3. 不存在 `audit.action='STARTED'` 行；
4. 调用方提供非空 `evidence`。

任一不满足即拒绝。**缺少 STARTED 审计不是未启动证据**；只有执行层给出的明确拒绝事实
（adapter start envelope / Host broker state）才算证据。

`release_zero_token_failure` 是另一条显式计费决策：只接受
`ZERO_TOKEN_NON_BILLABLE_REASONS`，要求 evidence，且调用方必须已确认
`positive_tokens == 0` 且 `positive_cost == 0`。零 token 本身不构成退款依据。

### 1.2 对账

| 场景 | 默认 bulk `reconcile(released)` | 精确 ID + `allow_launching=True` |
|---|---|---|
| `UNCERTAIN`，无 STARTED audit | 释放为 `RECONCILED_RELEASED` | 同左 |
| `LAUNCHING`，无 STARTED audit | 跳过（`skipped_phase`） | 释放为 `RECONCILED_NOT_STARTED` |
| `STARTED` 或有 STARTED audit | 跳过（`skipped_started`） | 仍拒绝释放 |
| `NULL` phase | 跳过 | 释放为 `RECONCILED_RELEASED` |
| `consumed` 决策 | 任意 RESERVED phase 提交为 `COMMITTED` | 同左 |

`allow_launching=True` 只对“精确 reservation_id + released”生效，防止批量误释放。

## 2. 启动事实分类

`l01/bridge.py::_start_outcome` 把执行层事实归一为四个值：

| start_outcome | 判定依据 | 后续动作 |
|---|---|---|
| `NOT_STARTED` | 适配器/Broker 明确 `BLOCKED/FAILED/REJECTED/MANUAL_REQUIRED`，且无 `launch_id`、无 host fact | 结算 `release_not_started` |
| `STARTED` | 适配器返回 `STARTED/RUNNING`，或 host fact 校验通过 | 进入 poll；终态至少按已启动结算 |
| `STARTED_UNVERIFIED` | Broker 已受理但 host fact 无法验证 | 仍 `confirm_started()`，进入 poll；无法确认结果时保留 `UNCERTAIN` |
| `UNKNOWN` | `mark_sent`/`begin_launch` 被拒、`adapter.start` 抛异常、Broker 回执丢失 | 保留预约，返回 `UNCERTAIN`，等待对账 |

关键规则：

- `BLOCKED` 不等于未启动；只有**启动阶段**的明确拒绝 marker 才算。
- 非 `PREPARED` 状态的 start 重放，只有 `BLOCKED/REJECTED/MANUAL_REQUIRED` 返回
  `PROCESS_NOT_STARTED`；`FAILED/UNCERTAIN` 返回 `NO_SAFE_REPLAY`，避免把已启动误判为未启动。
- 适配器构造失败、prepare 拒绝发生在发送前，属于 `NOT_STARTED`。
- `adapter.start` 异常无法区分“未发出”和“已发出但回执丢失”，一律 `UNKNOWN`。

## 3. 结算矩阵（L01 + B01）

`AuthorityGate.settle` 输出 `agenthub.l01.settlement/1`，字段：

```
schema, action, settled, status, start_outcome, billable,
billing_disposition, daily_refund_eligible, usage, result
```

| 启动事实 | 结果状态 | 用量/费用 | action | L01 预约 | B01 日额度 |
|---|---|---|---|---|---|
| `NOT_STARTED` | `BLOCKED/FAILED/REJECTED` | 任意 | `release_not_started` | `RELEASED` | 退款 |
| `NOT_STARTED` | 其他 | 任意 | `release_not_started` | `RELEASED` | 退款 |
| `UNKNOWN` | `UNCERTAIN` | 任意 | `uncertain` | `RESERVED` | 保留 |
| `UNKNOWN` | `FAILED` + 零 token 白名单 reason | 零 token/零费用 | `uncertain` | `RESERVED` | 保留 |
| `STARTED_UNVERIFIED` | `UNCERTAIN` | 任意 | `uncertain` | `RESERVED` | 保留 |
| `STARTED` | `FAILED` + 白名单 reason | 零 token 且零费用 | `release_zero_token` | `RELEASED` | 退款 |
| `STARTED` | `FAILED` + 白名单 reason | 零 token 但正费用 | `consume` | `COMMITTED` | 保留 |
| `STARTED` | 任意成功/失败终态 | 正 token 或正费用 | `consume` | `COMMITTED` | 保留 |
| `STARTED` | 产物 `REJECTED` | 任意 | `consume` | `COMMITTED` | 保留 |
| 无预约（pre-gate） | `BLOCKED/REJECTED/FAILED/MANUAL_REQUIRED` | 无 | 无 settlement | 无 | 退款 |

`daily_refund_eligible` 只由 L01 settlement 决定；`dispatch` 另加一道硬闸：
任何正 token 或正费用（含 `provider_reported_cost.amount`）一律不退款。

## 4. B01 日额度 debit 状态

```mermaid
stateDiagram-v2
    [*] --> DEBITED: daily_admission()\nledger.used +1, debits[debit_id]
    DEBITED --> REFUNDED: refund_daily_debit(debit_id)\nrefunded=true, used -1
    DEBITED --> REFUNDED: refund_daily_debits_for_attempt()\n崩溃后按 attempt_id 重建
    REFUNDED --> REFUNDED: 重复退款\n返回 already_refunded
    DEBITED --> DEBITED: 日期不匹配 / 未知 debit_id\n拒绝，不改变 used
```

- `debit_id` 由 `secrets.token_hex(16)` 生成，持久化在 ledger entry 的 `debits` 映射中。
- `refund_daily_debit` 用 debit 自带的 `ledger_path` 打开同一账本，按 `debit_id` 幂等。
- `refund_daily_debits_for_attempt` 用于进程崩溃丢失内存 debit 的场景：按
  `project/provider/model/attempt_id` 扫描当天 ledger，补记退款。
- 旧格式 debit（无 `debit_id`）保留内存 `refunded` 标志兼容，不参与跨进程幂等承诺。

## 5. 事务边界与崩溃窗口

| 崩溃点 | 持久化事实 | 恢复动作 |
|---|---|---|
| reserve 前 | 无 | 无 |
| reserve 后、gate 文档写入前 | L01 `RESERVED`，无 gate 文档 | `AuthorityGate.reserve` 捕获写入失败并 `release_not_started` |
| gate 文档写入后、`mark_sent` 前 | `RESERVED`，gate `sent=false` | 重试同一 attempt 返回 `DUPLICATE_SEND_REFUSED`，需人工检查 |
| `mark_sent` 后、`begin_launch` 前 | `RESERVED`，gate `sent=true`，phase 可能 `NULL` | 不能自动重发；精确对账可释放（无 STARTED audit） |
| `begin_launch` 后、adapter.start 前 | `RESERVED/LAUNCHING` | 默认对账跳过；`allow_launching=True` + 证据释放 |
| adapter.start 返回后、`confirm_started` 前 | 可能已启动，无 STARTED audit | 必须 `UNKNOWN`，保留预约 |
| `confirm_started` 后、settle 前 | `RESERVED/STARTED` | 只能 `consume` 或保留；不得释放 |
| settle 后、日额度退款前 | L01 已结算，B01 仍 DEBITED | `refund_daily_debits_for_attempt` 补退款 |
| 日额度退款后 | 两层均已结算 | 重复退款幂等返回 |

SQLite 事务保证单层状态迁移原子；跨层（L01 → B01）不是分布式事务，因此用
`settlement.daily_refund_eligible` + 持久化 `debit_id` 做可重放的补偿，而不是假装两层原子。