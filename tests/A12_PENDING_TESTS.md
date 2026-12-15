# A12 待接入测试清单（6a506de）

本清单只列**当前不能给出 PASS 结果**的验收点。合成框架通过 `tests/a12/contracts.py` 的逻辑契约解析接口；契约状态为 `PENDING` 时，用例以 `待接入` 跳过并写入 `PENDING` 记录，绝不伪造 PASS。

## 1. 必须等 B01 合并

| 契约 | 用例 | B01 分支已有接口 | 接入方式 |
|---|---|---|---|
| `b01.dispatch` | A12-012 | `r17/b01-core:agenthub_orchestration/control_plane.py` 的 `OrchestrationRouter.execute(task_id, *, caller_id, layer)`；`dispatch.py:execute_owner_step` | 在 `contracts.py` 把 `b01.dispatch.module/attr` 指向合并后的入口；复用 A12-001 的场景矩阵，把 `evaluate` 换成 `execute`，断言 receipt 与 authority provenance |
| `b01.executor` | A12-015 | `ExecutorPort`、`SharedControlPlane.executor`、`WorkerExecutor`、`HostAttempt`、`resolve_binding`（`runtime.py` / `resources.py` / `local.py`） | 新增合成 ExecutorPort，注入 `SharedControlPlane`；覆盖 `RESOURCE_NOT_FOUND/AMBIGUOUS/IDENTITY_MISMATCH/NOT_READY` 和 lost-ack 保留预留 |
| `b01.authority_snapshot` | 供 A12-005 升级 | 预期为服务端计算的权限/身份/额度/模型/epoch 快照 | 替换当前"调用方 authority 字段 + 注入 Port"的模拟方式，断言 `auth_source ∈ {trust_root, owner_lease}` 且不可由入参伪造 |

注意：`r17/b01-core` 的接口在**另一分支**，不在 6a506de；A12 工作树不合并、不修改这些实现。

## 2. 必须等 B03 / B06 合流

| 契约 | 用例 | 在制实现 | 接入方式 |
|---|---|---|---|
| `b03.async_submit` | A12-013 | `r17/b03-design` 仅有设计文档；`docs/R17_B03_DURABLE_EXECUTION.md:3` 明示未启用后台服务、未改公共接口 | 待公共 `submit/status/cancel/finish` 落地后，把 A12-008 的故障注入从 `ScriptedBroker` 换成真实异步 runner |
| `b03.session_disconnect` | A12-008 升级 | 预期为断连→UNCERTAIN→显式 reconcile 回执 | 接入后断言无自动重放、预算 CONSUMED 不释放 |
| `b03.supervisor` / `b06.workflow_uncertain` | A12-016 | `r17/b03-r2` 的 `quota_state/plan_store`；`r17/b06-supervisor` 的 `execution_supervisor.py`、`_orphan_recovery.py`、`_persist_workflow_state`/`_historical_workflow` | 需先与 b01 合流；断言隔离/取消/超时/重启后的状态一致，且 workflow 写盘失败投影为 UNCERTAIN |

`r17/b03-design`/`r17/b06-supervisor` 与 `r17/b01-core` 血缘不同，合流前不可把两套接口混在同一场景断言。

## 3. MCP 入口级跨层一致性

| 契约 | 用例 | 现状 | 接入方式 |
|---|---|---|---|
| `mcp.entry_parity` | A12-014 | Worker MCP `agenthub_workers/agenthub_mcp.py` 与 Controller MCP `personal/controller/mcp_server.py` 均未 import `agenthub_orchestration`；共享门控目前是 `provider_cli.inspect_project_authorization` | 待两入口统一走 B01 控制面后，用同一 task 分别调用 `ah_*` 与 `agenthub_*`，断言 status/reason_code/usage/模型请求数一致 |

A12-001 目前验证的是**同一 Router 对两种 layer 的判断一致**，不等于两个 MCP 入口已统一；这一区别已在验收矩阵中标注。

## 4. 待验证风险（尚无可执行用例）

- `agenthub_workers/parallel_dispatch.py:155-158`：`launch_budget.remaining is None` 时跳过 `INSUFFICIENT_LAUNCH_BUDGET` 检查。需确认未知额度是否应 fail-closed；确认后新增合成用例，不得先判 PASS。
- `agenthub_workers/parallel_dispatch.py:152-154`：`daily_budget.remaining is None` 会以 `TypeError` 进入 `BLOCKED`，阻断但 reason_code 不稳定；建议收敛为显式 `QUOTA_UNKNOWN` 后再断言。
- 真实 Provider、真实 TTY 审批、真实会话断开、真实 Windows 身份与真实计费：本轮 `NOT_RUN`，不纳入合成 PASS。

## 5. 接入约定

1. 先在 `tests/a12/contracts.py` 把 PENDING 契约改为 `AVAILABLE`，填写真实 `module/attr`，并保留 `expected` 作为接口说明。
2. 只改测试侧适配层与用例；若发现业务接口契约缺失，记录问题，不在 A12 分支修改业务实现。
3. 重跑 `python -B -X utf8 -m tests.a12.runner`，核对 `RESULTS.json` 中 PENDING 数下降、FAIL 数不增加。
4. 证据始终写入 `runtime/a12-runs/run-*/`，不写回源树。
