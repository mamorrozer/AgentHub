# R17-E01 语义差异矩阵

对照对象：`r17/final-core@3c7171d`（旧布局）vs `r17/d01-integration-rc@8312327`（新布局）。
判定口径：**同一语义在两侧的实现位置、强弱、是否等价**；只有「D01 缺失或更弱」才移植。

## A. 预算结算

| 维度 | final-core | D01 | 判定 |
|---|---|---|---|
| 结算对象 | 结果里 `quota_settlement`（布尔语义）+ `launch_started` | `billing_disposition` 枚举 + `daily_refund_eligible` 显式字段 | D01 更强 |
| 退款决策 | `dispatch._daily_refund_decision`：正向用量 → 结算 → `_launch_fact` → UNKNOWN | 同函数：正向用量 → 结算权威 → `launch_started/launch_verified` → 零token 白名单 → pre-gate → UNKNOWN | D01 分支更完整 |
| 代码位 | `agenthub_orchestration/dispatch.py` `_daily_refund_decision` | `src/agenthub_orchestration/dispatch.py:29`；`src/l01/authority.py:278 settle()` | — |
| 回归 | `tests/test_r17_b01_runtime.py` | `docs/audit/r17_b07/tests/test_b03_audit.py::test_zero_token_release_also_refunds_daily_debit`（通过）+ `tests/test_r17_e01_core_convergence.py::BudgetSettlement` | 保留 D01 |

## B. 启动事实

| 维度 | final-core | D01 | 判定 |
|---|---|---|---|
| 事实模型 | `_launch_fact()` 布尔：`launch_started`/`pid`/`job_id`/`start_receipt` | `start_outcome` 三态：`NOT_STARTED` / `STARTED` / `STARTED_UNVERIFIED` / `UNKNOWN` | D01 更强 |
| 明确拒绝 | `start_status in {BLOCKED,REJECTED,FAILED} and not _launch_fact` → settle(launched=False) | `_explicit_start_refusal()` (`src/l01/bridge.py:180`) → `gate.settle(start_outcome="NOT_STARTED")` | 等价，D01 区分 ACK 丢失 |
| 代码位 | `l01/bridge.py`（旧）L936–965 | `src/l01/bridge.py:180,931–1032` | — |
| 回归 | `docs/audit/r17_b07/tests/test_b03_audit.py::test_explicit_start_refusal_does_not_leave_uncertain_reservation` | 同测试在 D01 通过 | 保留 D01 |

## C. 可信证据

| 维度 | final-core | D01 | 判定 |
|---|---|---|---|
| 原语 | HMAC + 本地密钥 `VERIFICATION_SIGNING_KEY` | Ed25519 宿主签名（`key_provider` 的 broker crypto），公钥来自宿主信任库 | D01 更强 |
| 绑定 | identity + status + evidence 摘要 | identity + project + status + artifacts 摘要（`BODY_KEYS` 严格校验） | D01 更强 |
| 拒绝面 | 无 attestation 的 `REAL_VERIFIED` → 拒 | `validate_result_contract(..., attestation=None)` + 任意 verified 声明 → 拒 | 等价 |
| 代码位 | `agenthub_orchestration/contracts.py`（旧新增 156 行） | `src/agenthub_orchestration/evidence.py:317,422`；`src/agenthub_orchestration/contracts.py:282` | — |
| 回归 | `tests/test_r17_final_attestation.py`（final-core 独有） | `tests/test_r17_c03_trusted_evidence.py` + A12-005B | 保留 D01，不引入第二套 HMAC |

## D. 恢复隔离

| 维度 | final-core | D01 | 判定 |
|---|---|---|---|
| 栅栏 | `quarantine_expired`（C01 同源） | 同实现 + `D04` 监督器接线 | D01 更强（有接线） |
| 计划库导入 | 旧布局 `engine/` 顶层可导入 | **缺陷**：`from sqlite_init import …`，`import engine.plan_store` 失败 | 补 D01 |
| 代码位 | `engine/_orphan_recovery.py` | `src/engine/_orphan_recovery.py:20`、`src/engine/plan_store.py:39` | 已修 |
| 回归 | A12-016（真库） | A12-016（真库，新增）+ `tests/test_r17_e01_core_convergence.py::EngineNamespacePackage` | 已补齐 |

## E. MCP 工作流所有权

| 维度 | final-core | D01 | 判定 |
|---|---|---|---|
| 所有权 | 只信宿主事实；磁盘 QUEUED/RUNNING → `_historical_workflow` | 同（B02 冲突期落地） | 等价 |
| 原因码 | `WORKFLOW_STATE_WRITE_FAILED`（50638ee 后） | 同 + `WORKFLOW_OWNER_UNVERIFIED` 分离 | 等价 |
| 反重放面 | `_uncertain()` 带 `replay_allowed=False` | 写失败路径原本只置状态+原因 | 补 D01（已统一走 `_uncertain`） |
| 代码位 | `agenthub_workers/agenthub_mcp.py` | `src/agenthub_workers/agenthub_mcp.py:1831,1863,2235` | 已修 |
| 回归 | A12-016 后半段 | A12-016 后半段 + 新增模块 `WorkflowUncertain` | 已补齐 |

## F. 权限与 epoch（F8）

| 维度 | final-core | D01 | 判定 |
|---|---|---|---|
| 失败位置 | 执行器返回 `BLOCKED/APPROVAL_EPOCH_REQUIRED` | 合同层 `validate_task_contract` 直接拒绝；执行器 `runtime.py:87/94/100` 再兜底 | D01 更早（更严格） |
| 调用方契约 | 需要处理 BLOCKED 结果 | 需要处理 `ContractValidationError` | 记录为行为差异 |
| 回归 | `tests/test_r17_b01_runtime.py` | `tests/test_r17_c03_trusted_evidence.py::TestAuthorityEpoch`（通过）+ 审计回归已改为双形态容错 | 保留 D01 |

## G. 记账与文档（非运行时语义）

| 项 | final-core | D01 | 处置 |
|---|---|---|---|
| A12 contract | 012/015/016 → AVAILABLE | 仍 PENDING（描述「未合入」） | 移植并改写描述 |
| A12 断言 | 直接调用真实接口 | 仅 `contracts.require()` 占位 | 移植为真断言 |
| Leader Skill | 已反映双层接通 | 仍称 B02/B03/B06 未合入、Router 为目标接口 | 移植并逐项核对 |
| 工具面计数 | 27 | 文档 21、代码 27 | 统一为 27（21 + 6 治理作业） |
| 文档测试 | 读 27 真实面 | 硬编码 21 | 改为读 `TOOL_DEFINITIONS` |