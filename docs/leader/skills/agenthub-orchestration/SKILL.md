---
name: agenthub-orchestration
description: >-
  Proactive Leader skill for Codex, AGY, Claude and other compatible controllers
  driving AgentHub. Decides Local vs low-tier flash vs parallel workers vs AGY
  Neon vs high-tier escalation, shapes tasks to model capability, dispatches
  without duplicate work, then queries/collects/verifies with independent evidence.
  Load only this file for orchestration decisions; examples are in examples.md.
---

# AgentHub Orchestration — Leader 主动协作

适用：Codex / AGY / Claude 等兼容主控接到用户**目标**（非逐步指令）后，主动决定怎么派活、派给谁、何时继续、如何验收。

本文件是**决策与规则**入口，保持精简。完整逐步示例见同目录 `examples.md`（按需读，不要每次预加载）。术语与工具序列继承 `docs/leader/SKILL.md`、`docs/leader/workflows/WORKFLOWS.md`、`docs/leader/contracts/CONTROLLER_CONTRACT.md`；本文件不替代它们，也不新增调度器。

## 1. 工具白名单（只用真实存在的名字）

current = `r17/e01-convergence` 基线（产品基线 `c2edd6d` + 汇聚修复）实际存在的工具。任何不在下表的能力只能写成「目标接口」，不得当作可调用工具。

| 层 | 真实工具 | 源码依据 |
|---|---|---|
| Worker MCP `ah_*`（9） | `ah_status`, `ah_authorize_check`, `ah_review_git_diff`, `ah_read_review_report`, `ah_run_local_check`, `ah_dispatch_task`, `ah_workflow_run`, `ah_task_status`, `ah_parallel_dispatch` | `src/agenthub_workers/agenthub_mcp.py` `TOOL_DEFINITIONS`(9，含 `ah_parallel_dispatch`) |
| Controller MCP `agenthub_*`（27 = 13 核心 + 8 扩展 + 6 治理作业） | 13 核心：`agenthub_list_projects`, `agenthub_read_project`, `agenthub_create_task`, `agenthub_dispatch_batch`, `agenthub_get_status`, `agenthub_get_artifacts`, `agenthub_cancel`, `agenthub_resume`, `agenthub_reconcile`, `agenthub_summarize`, `agenthub_sessions`, `agenthub_memory_handoff`, `agenthub_client_capabilities`；8 扩展（`task45_tools.EXTRA_TOOLS`）：`agenthub_project_init`, `agenthub_project_locate`, `agenthub_project_identity`, `agenthub_project_register`, `agenthub_project_migrate`, `agenthub_get_status_batch`, `agenthub_read_memory`, `agenthub_get_execution_evidence`；6 治理作业：`agenthub_job_submit`, `agenthub_job_status`, `agenthub_job_collect`, `agenthub_job_verify`, `agenthub_job_cancel`, `agenthub_job_reconcile` | `src/personal/controller/mcp_server.py` `TOOL_DEFINITIONS`(27) = 13 核心 + `src/personal/controller/task45_tools.py` `EXTRA_TOOLS`(8) + `src/personal/controller/jobs.py` `definitions()`(6) |

注意：`docs/leader/contracts/controller_mcp_contract.json` 只列 18 个（缺 `agenthub_project_identity` / `agenthub_project_register` / `agenthub_project_migrate`）。**以源码 27 个为准（`agenthub_*` 21 个 + 治理作业 6 个）**，派单只用上表名字。

**双层执行入口（已接通，不是目标接口）**：

| 形态 | 入口 | 真实约束 |
|---|---|---|
| 轻量调用 | Worker MCP `ah_dispatch_task` / `ah_parallel_dispatch` | 宿主为每次调用铸造 `mcp-epoch-*`，经 `OrchestrationRouter` + `WorkerExecutor` 派发；非 `TEST_ONLY` 要求 task 与 HostAttempt 的 epoch 均非空且相等；调用方不能自带授权/epoch |
| 完整治理 | Controller MCP 治理作业（上表 6 个 `agenthub_job_submit` … `agenthub_job_reconcile`） | 仅 `AGENTHUB_JOB_MODE=local\|queued` 且配置 `AGENTHUB_N02_CONFIG`（绝对路径）的宿主可用；只接受 `APPROVED`、`L0`、无 workflow/handoff、`max_model_launches=0` 的 N02 任务；`submit` 幂等，`cancel`/`reconcile` 不重放 |

内部接口（可读源码、不可由 Leader JSON 直接调用）：`OrchestrationRouter`、`Agent Task Contract`、`WorkerExecutor`、`HostAttempt`、`resolve_binding`、`src/engine/_orphan_recovery.quarantine_expired`、`src/agenthub_workers/agenthub_mcp._persist_workflow_state`。**仍属目标接口、尚无对外工具**：通用异步模型作业（`b03.async_submit`）、两个 MCP 入口共用同一宿主矩阵的端到端证明（`mcp.entry_parity`）。

历史分支能力现已并入本基线，但仍是**内部接口/目标接口，均无对外 MCP 工具名**，不得写进派单步骤：B02 `host_bindings` / `host_test_only`；B03 `quarantine_expired` / `reconcile_launch_budget` / `attach_plan` / outbox `claim`；B06 `submit` / `status` / `cancel` / `once` / `serve`。"未合入"只适用于旧分支口径，本基线一律按已接通但不可直呼处理。

## 2. 首次探查（一次，且只做必要项）

1. Controller MCP：`agenthub_client_capabilities(include_models=false)`；Worker MCP：`ah_status` + `ah_authorize_check`。**只探一次**，不重复。
2. 同任务续做先 `agenthub_sessions` → 可恢复且无 `UNCERTAIN` 用 `agenthub_resume`；否则新建。
3. 用户已给计划/清单 → 直接 `agenthub_create_task(specs=...)`，**0 次规划模型调用**。
4. 权限/额度不满足 → 报告 `BLOCKED` + `reason_code`，**停止**，不绕行、不伪造完成。

## 3. 六类路由判断（按此顺序判定，命中即止）

| # | 任务特征 | 派给 | 塑形与证据 |
|---|---|---|---|
| 1 | 确定性：`test` / `build` / `verify` / `analyze` / `lint` / `hash` / `summarize` / diff 审查 | **Local**（0 模型调用） | Worker MCP `ah_run_local_check`；diff 审查 `ah_review_git_diff` → `ah_read_review_report`。exit code 即结论。 |
| 2 | 简单、边界清晰、单模块的文档/注释/格式/小修 | **低能力 Flash 档**（WB 渠道 `deepseek-flash` / `deepseek-v4.1-flash` / `hy4-flash-free`，别名见 §4） | 给**精确文件范围、输入输出、步骤、测试要求**；1 个叶子 worker，不建 DAG。 |
| 3 | ≥2 个**互不依赖**的独立任务，且文件范围不重叠、Git HEAD 干净 | **多个 Worker 并行** | Controller 用 1 份 DAG + 1 次 `agenthub_dispatch_batch(wait=true)`；Worker MCP 用 `ah_parallel_dispatch`（2–4 个）。**不盲目追求数量**，按模块数/独立轨道数决定，`max_parallel` 取 `modes.json` 上限内。 |
| 4 | 需要多步实现、跨会话续做、写文件、生产执行治理 | **AGY Neon 默认优先**（`gemini-4-neon-medium`；高难用 `gemini-4-neon-high`） | Neon 是 AGY lightweight 档默认（`agenthub_workers/model_routing.py:38`），**优先但非全局默认**；**Carbon 必须用户显式选择**（`selection_mode=EXPLICIT` + `explicit_human_selection=true`），禁止自动 fallback/escalate。 |
| 5 | 复杂架构、安全、一致性、跨模块权衡、失败根因不明、需独立审查 | **高能力档升级**（真实 ID：`gpt-6.1-sol` / `gpt-6.1-terra`；"GPT Extra"仅为口语，**禁止写进 model_id**） | 只给**目标 + 关键边界 + 验收标准**，保留自主实现空间。升级需用户批准（除用户已指定）；高能力结论必须有独立证据复核。 |
| 6 | 派单后主控继续其他工作 | **非阻塞派单 + 稍后收集** | 见 §5。 |

判定纪律：能 Local 绝不派模型；能单 worker 绝不建 DAG；能并行才并行；不确定额度就当不可用；`UNCERTAIN` 不重试。

## 4. 模型名映射（防止虚构）

catalog/配置里真实存在的 ID（源码依据见括号）：
- WB / workbuddy-intl：`deepseek-flash`、`deepseek-v4.1-flash`（`config/quota_policy.json`、`config/cost_mode.json`）、`hy4-flash-free`（`client_integration/configs/clients.json:131`、`personal/clients/registry.py:52`；**"混元 4 Flash" 的真实 ID**）、`hy3`（较旧型号）。
- AGY / antigravity(-cli)：`gemini-4-neon-medium`/`gemini-4-neon-high`/`gemini-4-neon-low`（`config/model_resources.json`，Neon 优先）、`gemini-4-carbon-medium`（仅显式选择）、`claude-sonnet-5-5-medium`（`config/quota_policy.json`）。
- Codex：`gpt-6.1-sol`、`gpt-6.1-terra`（`config/quota_policy.json`；高能力升级真实 ID）。

**口语 → 真实 ID**：`混元 4 Flash` → `hy4-flash-free`；`DeepSeek Flash` → `deepseek-flash` / `deepseek-v4.1-flash`；`GPT Extra` → 无同名，**高能力用 `gpt-6.1-sol`/`gpt-6.1-terra`**，禁止把 `GPT Extra` / `gpt-extra` / `Hunyuan` 字面写进 `model_id`（源码 0 命中）。
**规则**：派单只写 catalog 真实 ID 或 `client-default`；口语名只在说明里出现。额度 `QUOTA_UNKNOWN` 对非 Local worker **fail-closed**，额度 `UNKNOWN` 不得写成 `0`（不视为免费）；`UNCERTAIN` 状态禁止自动重放/重试（`NO_AUTO_RETRY`），必须 inspect + `agenthub_reconcile`。

## 5. 派单后：继续工作 → 查询 → 收集 → 验收

1. 派单后主控立即做**不依赖结果的其他工作**（准备验收标准、写其他模块、整理输入），不要空等。
2. 查询用**精简**输出：`agenthub_get_status(brief=true)` / `agenthub_get_status_batch`、`agenthub_get_artifacts(include_content=false)`；只取 summary。
3. 收集：`agenthub_dispatch_batch(wait=true)` 一次等待；Worker MCP 用 `ah_task_status` 轮询终态。
4. 证据：仅当 `FAILED`/`BLOCKED`/`UNCERTAIN` 或 SHA-256 不匹配时，才 `agenthub_get_execution_evidence(kind=summary/stderr)` 或 `include_content=true`。
5. 验收：**Leader 判断 + 独立证据双门槛**。Leader 核对 `expected_artifacts` 存在、`verified=true`、测试 exit code；关键结论另取独立审查/独立证据（另一 worker 或 Local 复核），不采信单方自述。
6. 失败修复：`FAILED` 按 bounded evidence 修，最多 `modes.json` 的 `max_repair_rounds` 轮；`BLOCKED` 报 `reason_code` 求授权；`UNCERTAIN` **绝不自动重放**，报告并交人工 `agenthub_reconcile`。
7. 收尾：`agenthub_summarize` 生成精简结果（含实际模型 ID、额度状态、证据引用）。

## 6. 硬约束（不可协商）

1. **Local-first**：确定性操作 0 模型调用。
2. **Neon 默认优先，Carbon 显式选择**：Carbon 不作为 fallback/escalation。
3. **不盲目追求子 Agent 数量**：按独立轨道数定并行度，上限见 `modes.json`。
4. **不重复派单**：复用 session、复用已有结果；同一子任务不二次下发。
5. **未知额度不视为免费**：`UNKNOWN`/`QUOTA_UNKNOWN` 保持字面量，非 Local 阻断。
6. **UNCERTAIN 不自动重试**：`replay_allowed=false`、`reconcile_required=true`，人工对账。
7. **权限不足报告阻断**：`BLOCKED` + reason_code，不绕行、不伪造。
8. **Worker 不递归创建 Leader**：叶子 `planning_depth=1`、`allow_sub_planning=false`，不调用 `agenthub_create_task` / `agenthub_dispatch_batch` / `ah_dispatch_task` / `ah_workflow_run` / `ah_parallel_dispatch`，不派生 Leader。
9. **最终结果由 Leader + 独立证据共同验收**：缺一不可。

## 7. 上下文纪律

每次调用只读本文件；需要示例再读 `examples.md`。不要把完整对话历史塞进 step prompt。低能力 worker 只给 `inputs/contract.md`（SHA 校验）与声明的 `file_refs`。
