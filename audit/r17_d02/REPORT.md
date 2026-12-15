# R17-D02 — 执行事务与额度一致性

- 工作树：`D:\AgentHub\dev\r17-d02-quota-consistency`
- 分支：`r17/d02-quota-consistency`
- 基线：`r17/b05-integration @ 723eb9e`
- Python：CPython 3.12.10（Windows x64）
- 约束：离线夹具；不调用真实 Provider；不修改真实预算/授权；不 push；不改公共 MCP 入口与 WorkBuddy 特有协议。

## 0. 结论

F3 与 F4 均已从“反例”变为“通过”，并补上了原报告没有覆盖的三类缺口：

1. **启动事实缺失不再被当成“未启动”**。`NOT_STARTED`、`STARTED`、`STARTED_UNVERIFIED`、`UNKNOWN` 四种事实分开建模；缺少 STARTED 审计只表示“未知”，不表示“未启动”。
2. **零 token 不再等于零费用**。结算同时检查 token 与客户端上报费用；任一项为正即按已计费处理。
3. **日额度退款改为按 `debit_id` 持久化幂等**，并支持进程崩溃后按 `attempt_id` 从 ledger 重建退款；重复退款、跨进程退款、外来 debit_id 均不会破坏账本。

验证结果：

- `audit/r17_d02/test_quota_consistency.py`：**16/16 通过**。
- 相关核心回归 12 个模块：**97/97 通过**。
- 两组多进程竞争 + 两组 `os._exit` 崩溃注入实验全部通过。
- B07 `test_b03_audit`：F3/F4 通过；仅 F1（`quarantine` 的 `PENDING` 围栏）失败，F1 属 B03 范围，本任务未触碰。

## 1. 原始反例（基线 723eb9e）

### F3：适配器明确拒绝启动，L01 仍留下 RESERVED

复现脚本：`audit/r17_d02/repro_f3_start_refusal.py`

基线输出（`evidence/f3_baseline.json`）：

```json
{
  "adapter_start_envelope": "BLOCKED / LAUNCH_BROKER_UNAVAILABLE (explicit refusal)",
  "bridge_status": "UNCERTAIN",
  "bridge_reason": "LAUNCH_BROKER_UNAVAILABLE",
  "quota_settlement": {"settled": false, "action": "uncertain"},
  "bucket": {"spent": 0, "reserved": 1},
  "reservations": [[1, "RESERVED"]],
  "lifecycle": [[1, "UNCERTAIN", null]]
}
```

问题不在“没有释放”本身，而在 bridge 把**执行层的明确拒绝**折叠成了 `UNCERTAIN`：
`_start_outcome` 缺失，`start` 返回 `BLOCKED` 后仍调用 `quota.uncertain()`，于是日额度也被保留。
这类预算没有任何恢复路径：人工不知道它是“没启动”还是“启动了但回执丢了”。

### F4：日额度退款与 L01 结算口径分叉

复现脚本：`audit/r17_d02/repro_f4_refund_divergence.py`

两个 case：

- A：L01 已 `COMMITTED`（`billing_disposition=BILLABLE_STARTED`，`daily_refund_eligible=false`），bridge 结果为 `FAILED`。
- B：零 token，但供应商上报 `provider_reported_cost.amount=0.02`。

基线输出（`evidence/f4_baseline.json`）：

```json
[
  {"case": "settlement-committed", "result_status": "FAILED", "daily_used_after": 0},
  {"case": "zero-token-positive-cost", "result_status": "FAILED", "daily_used_after": 0}
]
```

两个 case 都错误退款。根因：

1. `dispatch` 只看 `status/reason/launch` 标志，未读取 L01 的终态结算；
2. “零 token”被直接当成“零费用”，没有检查客户端上报费用；
3. 日额度 debit 没有持久化身份，退款只能依赖内存对象，重复调用/跨进程会重复扣减或无法补退。

## 2. 修复后的证据

### F3

`evidence/f3_fixed.json`：

```json
{
  "bridge_status": "BLOCKED",
  "quota_settlement": {
    "schema": "agenthub.l01.settlement/1",
    "action": "release_not_started",
    "settled": true,
    "start_outcome": "NOT_STARTED",
    "billable": false,
    "billing_disposition": "NOT_STARTED",
    "daily_refund_eligible": true
  },
  "bucket": {"spent": 0, "reserved": 0},
  "reservations": [[1, "RELEASED"]],
  "lifecycle": [[1, "SETTLED", "not_started_refused"]]
}
```

### F4

`evidence/f4_fixed.json`：

```json
[
  {
    "case": "settlement-committed",
    "daily_used_after": 1,
    "daily_billing_disposition": "BILLABLE_STARTED",
    "daily_refund": {"ok": false, "refunded": false, "reason": "not_eligible"}
  },
  {
    "case": "zero-token-positive-cost",
    "daily_used_after": 1,
    "daily_billing_disposition": "POSITIVE_USAGE_REPORTED",
    "daily_refund": {"ok": false, "refunded": false, "reason": "not_eligible"}
  }
]
```

## 3. 设计

### 3.1 三层事务模型

| 层 | 持久化 | 作用 | 不能用来推断 |
|---|---|---|---|
| L01 预约 | `quota.sqlite3` 的 `reservations` / `reservation_lifecycle` / `audit` | 串行化一次外部执行 | 不能因缺 STARTED 审计就认定未启动 |
| B01 日额度 | `daily_auto_budget.json` 的 `debits[debit_id]` | 限制每日执行次数 | 不能因已退款就认定供应商未计费 |
| 用量/费用 | settlement 的 `usage` | 记录 token 与客户端上报费用 | 零 token 不能证明零费用 |

三层各自幂等；跨层用 `daily_refund_eligible` + 持久化 `debit_id` 做可重放补偿，不假装分布式原子。

### 3.2 启动事实

`start_outcome` 四值：

- `NOT_STARTED`：执行层明确拒绝，且无 `launch_id` / host fact。
- `STARTED`：`STARTED/RUNNING` 或 host fact 校验通过。
- `STARTED_UNVERIFIED`：Broker 已受理但 host fact 无法验证；仍进入 poll，结果不明时保留 `UNCERTAIN`。
- `UNKNOWN`：`mark_sent`/`begin_launch` 被拒、`adapter.start` 异常、Broker 回执丢失。

规则：

- `BLOCKED` 只在**启动阶段**且无 launch 证据时才算明确拒绝；poll 阶段的 `BLOCKED` 不是。
- 非 `PREPARED` 状态的 start 重放：`BLOCKED/REJECTED/MANUAL_REQUIRED` → `PROCESS_NOT_STARTED`；`FAILED/UNCERTAIN` → `NO_SAFE_REPLAY`，防止把已启动误判为未启动。
- 适配器构造失败、prepare 拒绝发生在发送前 → `NOT_STARTED`。
- `adapter.start` 抛异常无法区分“未发出”和“已发出但回执丢失” → 一律 `UNKNOWN`。

### 3.3 结算判定

`AuthorityGate.settle` 输出 `agenthub.l01.settlement/1`：

```text
schema, action, settled, status, start_outcome, billable,
billing_disposition, daily_refund_eligible, usage, result
```

判定顺序：

1. 已有 terminal settlement → 幂等返回；
2. `UNCERTAIN` → `quota.uncertain`，保留；
3. 失败状态 + 零 token 白名单 reason + 零 token + 零费用 + 启动事实非 `UNKNOWN`：
   - `NOT_STARTED` → `release_not_started`；
   - 已启动 → `release_zero_token`；
4. `NOT_STARTED` → `release_not_started`；
5. 已启动 → `quota.complete`（不论成功/失败/产物拒绝）；
6. 无启动证据且非明确拒绝 → `quota.uncertain`，不臆造退款；
7. 异常 → `SETTLEMENT_EXCEPTION`，不谎报 `settled`。

### 3.4 释放与对账守卫

`release_not_started` / `resolve(not_started)`：

- evidence 必填；
- 仅 `RESERVED`；
- phase 仅 `NULL/LAUNCHING/UNCERTAIN`；
- 存在 `STARTED` audit 或 phase=`STARTED` → `ALREADY_STARTED`，绝不释放。

`reconcile_uncertain_reservations`：

- 默认 bulk 只处理 `UNCERTAIN`；
- 精确 ID 可处理 `NULL/UNCERTAIN`；
- `LAUNCHING` 只有“精确 ID + released + `allow_launching=True`”才处理；
- 任何 released 决策若存在 STARTED audit → `skipped_started`；
- `consumed` 可从任意 RESERVED phase 提交，写 `RECONCILED_CONSUMED`。

完整状态图与崩溃窗口见 `audit/r17_d02/transaction_state.md`。

### 3.5 日额度幂等

- `daily_admission` 生成 `debit_id = secrets.token_hex(16)`，写入 ledger `debits` 映射；
- `refund_daily_debit` 使用 debit 自带 `ledger_path`，按 `debit_id` 持久化 `refunded`；
- 重复退款 → `already_refunded`；
- 未知 `debit_id` → `unknown_debit_id`，拒绝；
- 日期不匹配 → `stale_or_missing_entry`；
- `refund_daily_debits_for_attempt(project, provider, model, attempt_id, ...)` 用于崩溃后重建并补退款；
- 旧格式 debit 保留内存 `refunded` 兼容。

### 3.6 dispatch 的统一口径

`_daily_refund_decision` 顺序：

1. 任何正 token / 正费用（含 `provider_reported_cost.amount`）→ 不退；
2. 有 `quota_settlement` → 以 `daily_refund_eligible` / `billing_disposition` 为准；
3. 无 settlement 的 legacy 结果：`launch_started/launch_verified=True` 时仅 `BLOCKED/FAILED/REJECTED + ZERO_TOKEN_NON_BILLABLE_REASONS` 可退；
4. 无 reservation、无 launch 的 pre-gate `BLOCKED/REJECTED/FAILED/MANUAL_REQUIRED` → 退；
5. 其余不退。

结果新增 `daily_billing_disposition` 与 `daily_refund`；退款异常记录 `daily_refund.ok=false`，不吞掉。

## 4. 代码变更

| 文件 | 变更 |
|---|---|
| `tools/engineering_ops/quota_state.py` | 新增 `reservation_state`、`release_not_started`；统一 `action/billable/already_settled`；重写 `reconcile_uncertain_reservations` 守卫；`resolve(consumed)` 支持任意 RESERVED phase |
| `l01/authority.py` | `settle(start_outcome=...)`；统一 settlement schema；零 token/零费用双检；`_save_outcome` 写 terminal + history；`reserve` 写 gate 文档失败时补偿释放 |
| `l01/bridge.py` | `_start_outcome` / `_start_evidence` / `_explicit_start_refusal`；明确拒绝、回执丢失、启动未验证、未知四路分流；公开结果补 `launch_verified` / `start_outcome` |
| `agenthub_workers/base.py` | `WorkerState.create(start_outcome=...)`；start 重放安全分类；Broker 异常按 `NOT_STARTED/STARTED_UNVERIFIED/UNKNOWN` 处理；本地 ledger 只在明确未启动时释放 |
| `agenthub_workers/broker_port.py` | `BrokerError.start_outcome`；Host Broker 返回分类；host fact 校验失败 → `STARTED_UNVERIFIED` |
| `agenthub_workers/adapters/manual.py` / `workbuddy.py` | 同步拒绝 envelope 标记 `start_outcome=NOT_STARTED` |
| `agenthub_workers/trust_policy.py` | `consume_daily_budget(debit_id, attempt_id)`；`debits` 持久化；`refund_daily_debit` 幂等；`refund_daily_debits_for_attempt` 崩溃重建 |
| `agenthub_orchestration/dispatch.py` | `_positive_usage_reported`；`_daily_refund_decision`；结果记录 disposition/refund |
| `personal/quota.py` | 透传 `release_not_started` 与 `allow_launching` |
| `tests/test_v052_dogfood_p0_fixes.py` | 有意行为变更：STARTED+UNCERTAIN 不再被 bulk released，改为 `resolve(consumed)` |

## 5. 实验

`audit/r17_d02/experiments.py` 输出 `evidence/experiments.json`。

### 5.1 release vs commit 竞争

8 轮 × 8 进程，同一 reservation 同时 `release_not_started` 与 `consume`：

- 每轮恰好 1 个 winner；
- `spent + reserved + remaining = 1`；
- 最终状态 `RELEASED`，`spent=0`、`reserved=0`。

### 5.2 日额度最后一个名额

8 进程争 `daily_limit=1`：

- 1 成功、7 失败；
- ledger `used=1`，`debits=1`。

### 5.3 启动后、结算前崩溃

子进程在 `confirm_started()` 后 `os._exit(73)`：

- 父进程看到 `RESERVED/STARTED`、`started_audit=true`；
- `released` 被拒；
- `resolve(consumed)` 成功；
- 最终 `COMMITTED`、`spent=1`、`reserved=0`。

### 5.4 发送后、启动前崩溃

子进程在 `begin_launch()` 后 `os._exit(74)`：

- 父进程看到 `RESERVED/LAUNCHING`；
- 默认 reconcile 拒绝；
- `allow_launching=True` + 证据修复为 `RECONCILED_RELEASED`；
- `refund_daily_debits_for_attempt` 重建并退款，daily used 从 1 降到 0。

## 6. 测试

命令：

```powershell
$env:PYTHONPATH = "D:\AgentHub\dev\r17-d02-quota-consistency"
python -B -m unittest -v audit.r17_d02.test_quota_consistency
python -B -m unittest tests.test_b03_quota tests.test_parallel_budget `
  tests.test_r17_b01_runtime tests.test_r17_b05_core_integration `
  tests.test_v052_trust_tiers tests.test_v051_provider_verification `
  tests.test_v052_dogfood_p0_fixes tests.test_v05_provider_integration `
  tests.test_final_provider_closure tests.test_personal_core `
  tests.test_j02_core_fixes tests.test_v060_cost_router
```

结果：

- 一致性测试：`Ran 16 tests ... OK`；
- 核心回归：`Ran 97 tests ... OK`；
- 合计 **113 tests OK**；完整输出见 `evidence/test_results.txt`。

B07 回归：

```text
Ran 3 tests
FAILED (failures=1)
FAIL: test_quarantine_covers_pending_unfinished_work
AssertionError: 'PENDING' == 'PENDING'
```

F3/F4 通过；F1 是 B03 quarantine 的既有缺口，本任务未修改该模块。

## 7. 有意行为变更与边界

### 7.1 有意变更

`tests/test_v052_dogfood_p0_fixes.py::test_timeout_override_and_zero_token_plus_uncertain_quota_recovery`
原断言“已 STARTED 的 UNCERTAIN 可被 bulk released”与新安全口径冲突。现改为：

- bulk released `settled=0`、`skipped_started=[rid]`、`remaining_reserved=1`；
- 再用 `QuotaState.resolve(rid, "consumed")` 提交，最终 `spent=1/reserved=0`。

这是**有意收紧**：已启动的预约不能靠批量对账退款，只能保守提交或人工精确处理。

### 7.2 未覆盖

- 未调用真实 Provider / 真实 Host Broker 做端到端启动；Host Broker 启动事实用离线 fake 与 journal 实验覆盖。
- 未修改公共 MCP 入口、WorkBuddy 特有协议、B03 quarantine（F1）。
- 日额度跨自然日边界只按 ledger 日期键验证，未做跨时区/夏令时实验。
- Windows 文件锁与 SQLite 并发已在本地验证；未在 Linux 多进程环境重复。

## 8. 复现

```powershell
$py = "C:\Users\Song\AppData\Local\Programs\Python\Python312\python.exe"
$wt = "D:\AgentHub\dev\r17-d02-quota-consistency"
$base = "D:\AgentHub\dev\r17-worktrees\b05-core-integration"

# 基线反例（退出码 1）
& $py -B audit\r17_d02\repro_f3_start_refusal.py --repo $base
& $py -B audit\r17_d02\repro_f4_refund_divergence.py --repo $base

# 修复后（退出码 0）
& $py -B audit\r17_d02\repro_f3_start_refusal.py --repo $wt
& $py -B audit\r17_d02\repro_f4_refund_divergence.py --repo $wt

# 实验（需要 PYTHONPATH=$wt）
& $py -B audit\r17_d02\experiments.py --out audit\r17_d02\evidence\experiments.json
```

## 9. 本地 SHA

提交后由 `git rev-parse HEAD` 生成，记录在 `audit/r17_d02/LOCAL_SHA.txt`；源文件哈希见
`audit/r17_d02/evidence/SHA256SUMS`。未 push。