# Leader 连接与双层架构指南（Codex / AGY / Claude）

Codex、AGY（Antigravity）与 Claude Code 可互换担任 AgentHub **主控（Leader）**，当前分别通过两套独立的 MCP 入口调度 Local 及多类 Worker：轻量调用入口（Worker MCP `ah_*`）与完整治理入口（Controller MCP `agenthub_*`）。AgentHub 负责控制器、项目授权、门控与 Local Worker；主控自身的模型请求与 AgentHub Worker 执行是两条独立链路。

## 角色分层

- **主控（Leader）**：Codex / AGY / Claude，负责任务拆解、DAG 编排与结果核验。
- **Agent Runtime**：两套独立 MCP 服务与 Local/Worker 执行环境：
  - **Worker MCP（`ah_*`）**：`<AGENTHUB_ROOT>/scripts/bin/agenthub-mcp.cmd`（`python -m agenthub_workers.agenthub_mcp`，工具以 tools/list 为准），轻量调用入口。
  - **Controller MCP（`agenthub_*`）**：`<AGENTHUB_ROOT>/personal/controller/mcp_server.py`（21 个工具，`AGENTHUB_MCP_PROFILE=readonly` 时 13 个），完整治理入口。
- **Model Service**：`Neon`（AGY 自动默认）、`Carbon`（禁止自动 fallback/escalate）、`Codex`、`DeepSeek` 等。
- **Channel**：MCP（`2025-06-18`）、CLI 或 Host/Broker 调度通道。

## 安装与项目级连接

1. 解压 AgentHub，运行 `install.cmd`、`wizard.cmd`，首次使用选择 `local / offline`。
2. 在项目目录创建项目级 MCP 配置：Controller MCP 推荐使用 `tools/leader_connect/generate_project_config.py` 生成；Worker MCP 或其他客户端可参考 `config_templates/`（如 `agenthub_mcp.mcp_config.json`、`project.agents.mcp_config.json`）并替换所有占位符。
3. 启动主控并绑定该项目配置（例如 `claude --mcp-config <项目配置文件>`）。连接 Controller MCP 后先调用 `agenthub_read_project` 与 `agenthub_get_status`；连接 Worker MCP 后先调用 `ah_status` 与 `ah_authorize_check`，确认服务端状态、项目路径与可用工具。
4. 只有项目级配置完整且通过 `trust-root`、`owner` 审批、额度及 `Host/Broker` 门控时，才可提交真实在线执行步骤；默认保持 `local / offline`。

## 轻量调用入口、完整治理入口与未来统一协议

- **`ah_*`（Worker MCP 轻量调用入口）**：提供 `ah_status`、`ah_authorize_check`、`ah_run_local_check`、`ah_review_git_diff`、`ah_read_review_report`、`ah_dispatch_task`、`ah_parallel_dispatch`、`ah_workflow_run`、`ah_task_status`（共 工具以 tools/list 为准）。适用于低风险、只读、代码审查或单模块叶节点任务，但**不绕过** `trust-root`、owner 审批、额度或 `Host/Broker` 权限门控。
- **`agenthub_*`（Controller MCP 完整治理入口）**：提供 `agenthub_list_projects`、`agenthub_read_project`、`agenthub_create_task`、`agenthub_dispatch_batch`、`agenthub_get_status`、`agenthub_get_status_batch`、`agenthub_get_artifacts`、`agenthub_get_execution_evidence`、`agenthub_cancel`、`agenthub_resume`、`agenthub_reconcile`、`agenthub_summarize`、`agenthub_sessions`、`agenthub_memory_handoff`、`agenthub_client_capabilities`、`agenthub_project_init`、`agenthub_project_locate`、`agenthub_project_identity`、`agenthub_project_register`、`agenthub_project_migrate`、`agenthub_read_memory`（共 21 个工具）。适用于高风险、长任务、写文件、并行 DAG、状态恢复与生产执行治理。
- **`Agent Task Contract` 与 `OrchestrationRouter` 现状声明**：`Agent Task Contract` 是规划中供 `ah_*` 与 `agenthub_*` 两层未来共用的统一任务协议；**目前 `OrchestrationRouter` 尚未接入这两个真实入口**，两套 MCP 入口在运行时仍互相独立。切勿将规划中的目标架构描述为当前已完成的运行时能力。
- **安全与路由约束**：
  - **Local-first**：确定性任务（测试、构建、校验、lint、哈希）优先使用 `local` 或 `ah_run_local_check`（AgentHub 侧 0 模型调用）。
  - **模型分档**：`Neon` 为 AGY 自动默认；`Carbon` 禁止自动 fallback 或自动 escalate。
  - **Worker 禁止递归规划**：Worker 固定以 `planning_depth=1`、`allow_sub_planning=false` 运行，禁止递归创建 Leader、子 DAG 或调用 `agenthub_create_task` / `ah_dispatch_task` / `ah_workflow_run` / `ah_parallel_dispatch`。
  - **UNCERTAIN 禁止自动重放**：`UNCERTAIN` 必须人工核查状态与产物后执行 `agenthub_reconcile`，严禁自动重放。
  - **UNKNOWN 用量不得写为 `0`**：未知或未上报的 token/额度用量必须如实记为 `UNKNOWN`，不得写为 `0` 或假装免费。
  - **门控不可绕过**：所有在线执行均受 `trust-root`、`owner` 审批、额度与 `Host/Broker` 门控约束。

## 凭据与环境变量

将外部模型 API Key（如 DeepSeek）保存在用户终端环境变量中，不写入项目配置或 AgentHub 文件。AgentHub 不读取或保存此类密钥。

## 现有真实 E2E 状态边界

- **已验证**：Local 确定性执行与受控合成回归。
- **未完成真实 E2E / 仍受限**：`WorkBuddy CN`、`DeepSeek`、`ACP`、`Codex Worker`、`Production Host` 的真实端到端链路均未完成最新真实在线验收（默认关闭、受门控或仅限合成/实验状态）；`OrchestrationRouter` 尚未接入 `ah_*` 与 `agenthub_*` 入口，跨层 `Agent Task Contract` 统一路由尚未落地。本文档更新不代表已完成模型接入、跨层统一路由或生产部署。
