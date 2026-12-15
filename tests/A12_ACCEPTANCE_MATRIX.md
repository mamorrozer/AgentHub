# R17-A12 跨层合成验收矩阵

- 基线：`6a506de6929b6e6dc0314805dfe4f8bb238e4b4d`
- 分支：`r17/a12-orchestration-acceptance`（独立 worktree，未 push）
- 证据类型：`SYNTHETIC`；`real_model_requests = 0`
- 解释器：Python 3.12.10；命令：`python -B -X utf8 -m tests.a12.runner`（在 worktree 根，需 `PYTHONPATH=<root>`）
- 最后一次完整运行：`runtime/a12-runs/run-1797321443685/`（`RESULTS.json`、`SHA256SUMS.txt`、逐用例 `case-*.json`；`runtime/` 被 Git 忽略）
- 汇总：18 个用例 → **11 PASS / 2 FAIL / 5 PENDING（待接入）/ 0 ERROR**

> 本轮只新增测试与测试辅助文件，未修改 `agenthub_orchestration/`、`agenthub_workers/`、`tools/engineering_ops/` 或任何公共编排接口。FAIL 是测试按验收要求如实检出的基线缺口，不是夹具错误；不得改写为 PASS。

## 结果表

| 用例 | 验收项 | 契约 / 实测入口 | 结果 | 关键证据 |
|---|---|---|---|---|
| A12-001 | 同一任务经轻量/完整治理入口授权判断一致（8 个场景） | `OrchestrationRouter.evaluate` + 注入的 registry/catalog/task_center/broker Port | **PASS** | 两层的 `status/reason_code/model_request/replay_allowed/reconcile_required` 五元组逐场景相等 |
| A12-002 | Local-first 零模型调用 | `fastpath.decide` + Router | **PASS** | `format`/`run_only test` → `route=local, model_calls=0`；`fix+read tag` 仍为 1 call；Router 结果 `model_request=NONE`；合成 Provider 调用 0 |
| A12-003 | WorkBuddy CN 未验证保持人工交接 | Router `MANUAL_REQUIRED` + `WorkBuddyManualAdapter` | **PASS** | `MANUAL_ONLY`；生成 `handoff/REQUEST.json`；`start`/`poll` 为 `MANUAL_REQUIRED`；`auto_dispatch_candidate=False` |
| A12-004 | 权限/身份/额度未知 fail-closed | `validate_task_contract` + Router | **PASS** | `PERMISSION_UNKNOWN` / `IDENTITY_UNKNOWN` / `QUOTA_UNKNOWN`；结果均为 `BLOCKED`、usage=UNKNOWN、数值字段 null |
| A12-005 | 调用方伪造 VERIFIED 不能取得执行资格（准入路径） | 可信 registry/catalog Port 覆盖入参 VERIFIED | **PASS** | 入参全 VERIFIED 但 registry=MANUAL_REQUIRED → `MANUAL_REQUIRED/MANUAL_ONLY`，无 admitted 标记 |
| A12-005B | 结果侧伪造 `execution_verified` 必须被拒绝 | `make_result_contract` / `validate_result_contract` | **FAIL** | `test_only=False` + `evidence_tier=REAL_VERIFIED` + 调用方自填 evidence 被接受；违反验收要求 |
| A12-006 | 任务幂等与重复派单拒绝 | `BudgetLedger` + `attempt_key` + manual adapter | **PASS** | 同 attempt 二次 reserve=`IDEMPOTENT`；不同 attempt 在 max_launches=1 时 `BUDGET_EXHAUSTED`；manual 二次 prepare=`IDEMPOTENT_REPLAY` |
| A12-007 | 多 Worker 并行预算争抢 | 8 线程共享 `BudgetLedger`，max_launches=2 | **PASS** | 恰好 2 `RESERVED` / 6 `BUDGET_EXHAUSTED`；consume 后 available=0；释放 CONSUMED 返回 `CONSUMED_NOT_RELEASED` |
| A12-008 | 进程崩溃/超时/取消/会话断开 | `SyntheticLifecycleRunner` + `ScriptedBroker` 故障注入 | **PASS** | crash 保留 RESERVED 不 CONSUMED；timeout→cancel；cancel→CANCELLED；disconnect→UNCERTAIN+reconcile；全程 0 模型调用 |
| A12-009 | UNCERTAIN 不允许自动重放 | TaskCenter gate + `can_replay` + `retry_decision` | **PASS** | `UNCERTAIN_REPLAY_FORBIDDEN`、`replay_allowed=false`；`can_replay("UNCERTAIN")=false`；UNKNOWN 返回 `NO_AUTO_RETRY` |
| A12-010 | 产物哈希 / Git diff / 测试结果 / 用量对账 | 隔离 Git 仓库 + `manifest` + `git_context` + `summarize_usage` | **PASS** | diff 指纹 40/64 hex；输入与产物 SHA-256 重算一致；token 累计正确 |
| A12-010B | WorkBuddy 未知 credits 不得记 0 | `summarize_usage` | **FAIL** | credits 全为 None 的阶段返回 `credits=0.0`；违反"未知不得记 0" |
| A12-011 | 未知用量不得记录为 0（契约层） | `unknown_usage` + `validate_result_contract` | **PASS** | 未知 usage 数值字段全 null；把 `total_tokens` 改成 0 被 `UNMEASURED_USAGE_ZERO_FORBIDDEN` 拒绝 |
| A12-012 | B01 共享控制平面统一派单 | `b01.dispatch` | **PENDING** | 6a506de 无 `execute`；接口在 `r17/b01-core` |
| A12-013 | B03 异步执行提交与生命周期事件 | `b03.async_submit` | **PENDING** | 仅有设计/原型，公共接口未落地 |
| A12-014 | 轻量/完整 MCP 入口共用授权决策 | `mcp.entry_parity` | **PENDING** | 两个 MCP 入口均未 import `agenthub_orchestration` |
| A12-015 | B01 `ExecutorPort` / `WorkerExecutor` / `resolve_binding` | `b01.executor` | **PENDING** | 相关模块只在 `r17/b01-core`，未合并 |
| A12-016 | B03/B06 监督循环与 workflow UNCERTAIN 投影 | `b03.supervisor` / `b06.workflow_uncertain` | **PENDING** | 基线 `_persist_workflow_state` 静默 except pass；加固仅在 `r17/b06-supervisor` |

## 阻断项（需业务侧修复后重跑）

1. **A12-005B — 结果侧 VERIFIED 自证**：`agenthub_orchestration/contracts.py:395-430` 允许调用方同时提供 `test_only=False`、`evidence_tier=REAL_VERIFIED` 和任意 evidence 来通过 `_validate_verification`，而 `test_only`(:578) 与 evidence(:582) 本身也来自入参。验收要求"调用方伪造 VERIFIED 不能获得执行资格"未满足。
2. **A12-010B — 未知 credits 记 0**：`agenthub_workers/adapters/workbuddy_usage.py:141-174` 在阶段 credits 全为 None 时给出 `credit_status=partial`，随后 `credits` 按 `overall != "unknown"` 分支返回 `0.0`。验收要求"未知用量不得记录为 0"未满足。

两项均已写成断言型测试；在业务修复前保持 FAIL，不作豁免、不标 PASS。

## 明确未纳入 PASS 的边界

- 两个真实 MCP 入口的跨层一致性未端到端实测；Router 目前只是准入预览，没有宿主发车路径。
- 本轮未执行真实 Provider、真实 CLI、真实 TTY 审批或真实会话断开；全部为合成故障注入。
- `parallel_dispatch.py:155-158` 对 `launch_budget.remaining=None` 跳过预算检查，属**待验证**风险，尚未有可执行用例（见 `A12_PENDING_TESTS.md`）。
