<div align="center">
  <h1>AgentHub</h1>
  <p><strong>面向本地开发项目的个人 AI 协作工作台</strong></p>
  <p>从项目接入、任务草稿到人工审批执行，把上下文与结果证据留在本机。</p>
  <p><code>Windows</code> · <code>Local-first</code> · <code>Cost-aware</code> · <code>Evidence-driven</code> · <code>Preview</code></p>
  <p>
    <a href="START_HERE.md">快速开始</a> ·
    <a href="docs/AGENTHUB_CAPABILITIES.md">能力总览</a> ·
    <a href="docs/MODULE_MAP.md">目录与模块地图</a> ·
    <a href="docs/INSTALL_AND_USAGE_zh.md">安装指南</a> ·
    <a href="https://github.com/mamorrozer/AgentHub/releases">版本与历史下载</a> ·
    <a href="README.en.md">English</a>
  </p>
  <img src="docs/assets/agenthub-console-preview.svg" alt="AgentHub 控制台界面示意" width="920">
  <p><sub>控制台界面示意，用于展示布局与视觉方向；不代表所有功能均已通过验收。</sub></p>
</div>

> **v0.6.1-preview 本地预览候选** · [并行派单与回归](docs/V060_PARALLEL.md) · [MIT 许可证](LICENSE)。包的身份以 `VERSION.json` 的 `version` / `channel` / `build_id` 为准；0.6.0 等历史版本记录保留在[变更记录](CHANGELOG.md)。真实模型验收、正式发布和生产级认证单独记录，本预览不宣称已经完成。

## 从项目到结果

| 01 · 接入项目 | 02 · 整理任务 | 03 · 本机审批 | 04 · 回读证据 |
| --- | --- | --- | --- |
| 扫描仓库，选择只读接入或复制。 | 写下目标，校验后暂存草稿。 | 在 Windows 终端核对摘要、亲自确认，再发起执行。 | 从任务账本回读状态、结果和产物。 |

## 能力与阶段

三个设计取向不是口号，而是可以逐条核对的产品约束：

- **Local-first**：数据根是唯一权威，缺失即拒绝启动而不回落历史目录；控制台只监听 `127.0.0.1`；审批在本机交互式终端逐字确认。
- **Cost-aware**：先跑 0-Token 检查，派单默认 `dry_run`，高成本池只服务审查与高风险；额度姿态只是建议，真正阻断的是熔断。
- **Evidence-driven**：任务账本是唯一登记权威，产物按 SHA-256 校验，结论按 `REAL` / `SYNTHETIC` / `NOT_RUN` 分栏。

每项能力只落在四档之一：**已验证**（有本机证据）、**已实现待验证**（代码与门控在，真实外部链路没跑通）、**适配器阶段**（适配器就绪，依赖未部署，默认 fail-closed）、**规划阶段**（只有路线图条目）。

| 能力 | 阶段 |
| --- | --- |
| 本机安装、数据根、版本迁移、备份恢复、诊断 | 已验证 |
| 8 视图控制台、项目接入、任务草稿、账本回读 | 已验证 |
| Local 确定性执行（需求 / 测试 / 审查模板） | 已验证 |
| 0-Token MCP 工具、Controller MCP、额度只读观测 | 已验证 |
| worktree 并行派单、异步工作流、跨模型独立审查 | 已实现待验证 |
| Worker / Advisor 真实模型执行 | 适配器阶段 |
| 宿主低权限隔离（Production Host） | 适配器阶段 |
| 自动派单、异步回调、跨会话无人值守 | 规划阶段 |

真实能力矩阵、带阶段配色的 Mermaid 架构图和 Roadmap 见[能力总览](docs/AGENTHUB_CAPABILITIES.md)。

## 工作台一览

| 任务中心 | 测试工作台 |
| --- | --- |
| ![AgentHub 任务中心界面截图](docs/assets/agenthub-workbench.jpg) | ![AgentHub 测试工作台界面与合成回环示例](docs/assets/agenthub-testing.jpg) |
| 项目任务、执行状态和结果证据的工作区。 | 合成回环测试示例；不代表在线模型或真实 Provider 执行。 |

## 安装 Preview 版

下载 Windows ZIP，并与同名 SHA-256 校验文件一起保存。安装 **CPython 3.12 x64**，将 ZIP 解压到独立可写目录，在该目录打开 Windows 终端。首次启动时指定独立数据目录，避免把运行状态写入程序目录。

```bat
install.cmd
wizard.cmd --client local --mode offline --yes --data-root "%LOCALAPPDATA%\AgentHub\preview-data"
doctor.cmd
start.cmd
```

`wizard.cmd` 的公开参数：`--yes`（非交互接受终端上显示的值）、`--port <端口>`（记录控制台端口）、`--dry-run`（只显示将要写入的内容，不写文件）、`--allow-data-root-change`（换到新的空数据根，旧数据不迁移）、`--force`（`config.json` 已存在且确需重写时）。`scripts\wizard.cmd` 是另一套内部兼容入口（`agenthub_install.cli`，用 `--force-data-root` / `--keep-data-root`），不要和根目录命令的参数混用。根据启动输出中的本机地址打开控制台；结束后运行 `stop.cmd`。Browser MCP 需要额外安装 Node.js 22 和浏览器，可通过 `install-browser.cmd` 配置。详细步骤见[安装与使用](docs/INSTALL_AND_USAGE_zh.md)。

首次向导只会自动初始化**全新的空数据根**。选中的目录若已有数据、但缺少 AF05 授权纪元，向导会以 `DATA_ROOT_MIGRATION_REQUIRED` 停止并保留数据。迁移前请按[已有数据根迁移步骤](docs/INSTALL_AND_USAGE_zh.md#已有数据根迁移)检查、预检并确认快照计划；不要手工创建纪元文件。

### 创建并执行第一个任务

1. 在「项目」页导入工程，并确认状态为「已就绪」。
2. 在「任务中心」写下目标，校验后将任务写入草稿箱。
3. 在真实 Windows 交互式终端运行 `agenthub-admin.cmd task-scan`，再运行 `agenthub-admin.cmd task-approve <task-id>`。逐项核对终端列出的工程、目标、权限、有效期和审批摘要，然后亲自逐字输入确认短语。网页请求、管道输入和测试模式都不能替代人工审批。
4. 审批完成后，单独运行 `agenthub-admin.cmd task-run <task-id>`；用 `agenthub-admin.cmd task-result <task-id>` 回读，并在任务中心核对账本和历史。
5. 检查产物与报告。测试工作台中的合成回环是独立测试示例，不等同于真实 Provider 执行。

## MCP 工具（9 个）

本机有两套互不相同的 MCP 服务，接入时不要混用：

- **Worker MCP**：根目录 `agenthub-mcp.cmd`（`src/agenthub_workers/agenthub_mcp.py`），stdio 暴露下面 9 个 `ah_*` 工具，负责 0-Token 本地检查、跨模型审查，以及向 Worker / Advisor 派单。接入配置见[客户端接入指南](docs/AGENT_INTEGRATION_GUIDE.md)。
- **Controller MCP**：`src/personal/controller/mcp_server.py`，暴露 21 个 `agenthub_*` 工具（项目登记、任务草稿、状态与产物回读），客户端配置由 `agenthub_n03 mcp generate` 生成。说明见 [MCP 工具指南](docs/MCP_GUIDE.md)。
- **Browser MCP**（L03）：由 `install-browser.cmd` 配置的 Node.js 侧浏览器工具，不承担模型派单。

Worker MCP 的 9 个工具仍走同一套 trust-root、owner 租约与每日预算门控，不会绕过本机审批：

| 工具 | 作用 | 模型调用 |
| --- | --- | --- |
| `ah_status` | 只读检查 Host Trust、供应商钉扎、有效租约与工程就绪，并给出 `live_quota` 额度姿态 | 0 |
| `ah_authorize_check` | 只读核验某工程 / provider / model 是否已满足全部门控与预算，不授予租约、不改状态 | 0 |
| `ah_run_local_check` | 在允许清单内运行本地构建/测试命令，返回退出码与精简的失败/错误摘要 | 0 |
| `ah_review_git_diff` | 自动推导 git diff 与依赖，核验租约后做跨模型独立审查并写入报告；`dry_run` 只返回上下文 | 0（`dry_run`/拦截）或 1 |
| `ah_read_review_report` | 只读读取工程内审查报告，带路径穿越拦截、截断与严重度过滤 | 0 |
| `ah_dispatch_task` | 向 Worker 派发有界编码 / 补测 / 定向修复任务，可先 `dry_run` 预检 | 0（`dry_run`）或 1 |
| `ah_parallel_dispatch` | 在干净 HEAD 上并发 2–4 个输出互斥的任务，合入后跑回归，仅通过才建本地候选分支；默认 `dry_run` | 0（默认）或每任务 1 |
| `ah_workflow_run` | 异步多阶段工作流（实现 → 本地验证 → 独立审查 → 可选返工），立即返回 `run_id` | 1 次以上 |
| `ah_task_status` | 只读轮询工作流进度与最终报告路径 | 0 |

建议先用 `ah_status` / `ah_authorize_check` 核对门控，再用 `ah_run_local_check` 取 0 成本基线，最后才调用需要模型的工具。并行派单的输入输出约定与失败处理见[并行派单与回归](docs/V060_PARALLEL.md)。

## 三种执行角色

| 角色 | 职责 | 真实验收边界 |
| --- | --- | --- |
| **Local** | 审批通过后按本地固定模板执行确定性步骤（需求、测试、审查），以当前 Windows 用户身份运行，不调用模型。 | 本地确定性任务与真实产物哈希已实测；任意代码生成不在已验证范围，能力检查会拒绝不支持的步骤。 |
| **Worker** | 由外部 CLI 模型（Antigravity `agy.exe` / Codex CLI）承担编码、补测与定向修复，经 MCP 工具派发，必须满足 trust-root、owner 租约与预算。 | 默认关闭、在线预算为 0。模型目录中相关条目仍为 `execution.verified=false`、`auto_executable=false`；AgentHub 侧 Worker 端到端真实模型执行 **NOT_RUN**。 |
| **Advisor** | 审查与高风险档使用的高成本模型（Claude 池），负责独立复核与返工判定。 | 仅当角色/风险路由到 `review_or_high_risk`（或显式指定 Claude 模型）时调用；经 `antigravity-cli` 且 Claude 池剩余低于 30% 时返回 `ADVISOR_QUOTA_CIRCUIT_OPEN`，需显式 `force_override` 才放行。真实 Advisor 调用同样未验收。 |

额度采集本身是只读的真实观测：`agy.exe usage --json` 的余量会进 `ah_status` 的 `live_quota`。但额度姿态只是建议，见下节边界。

## 组件如何协作

```mermaid
flowchart LR
    UI["本机浏览器工作台"] --> GW["Loopback HTTP 网关"]
    MCP["MCP 客户端"] --> Tools["agenthub-mcp · 9 个 ah_* 工具"]
    MCP --> Controller["Controller"]
    GW --> Catalog["项目目录与上下文"]
    GW --> Ledger["任务草稿与账本"]
    Controller --> Catalog
    Terminal["本机终端与交互审批"] --> Ledger
    Ledger --> Local["授权后的 Local 执行"]
    Tools --> Local
    Tools -. 可选 .-> Worker["Worker：外部 CLI 模型"]
    Worker -. 复核/返工 .-> Advisor["Advisor：高成本复核模型"]
    Local --> Evidence["结果、日志和产物"]
    Tools --> Evidence
    GW --> Testing["测试与报告"]
    Testing --> Evidence
```

## 权限与当前边界

- 在线 Worker 默认关闭，在线预算默认为零。Worker 与 Advisor 的真实模型执行不在本地 Preview 的默认验收范围内。
- **额度姿态只是建议**：Gemini 池剩余低于 30% / 20% 时只输出 `quota_mode` = `THIN_HUB` / `RECOVERY` 与 `thin_hub_recommended=true`，不会自动降级模型、裁剪上下文或暂停派单。真正阻断的是 `ADVISOR_QUOTA_CIRCUIT_OPEN`（`antigravity-cli` 通道、Claude 池 < 30%）和 `REWORK_CIRCUIT_BREAKER`（异步工作流返工达 3 轮后交回人工）。
- Local 执行使用当前 Windows 用户的权限。只接入你信任的工程，并在每次审批时核对项目、目标和动作。
- 本机 TTY 审批确认的是一次明确任务；它不提供操作系统沙箱，也不能隔离同一 Windows 账户下有权运行任意代码的程序。Windows VM 与真实浏览器隔离仍需单独验收。
- 项目使用 [MIT 许可证](LICENSE)。[第三方声明](THIRD_PARTY_NOTICES.md)记录第三方组件的许可与归属；该文件里关于本项目自身许可证的历史表述以 `LICENSE` 为准。

开发环境与验证命令见[贡献指南](CONTRIBUTING.md)；已知限制和版本变化见[已知限制](docs/KNOWN_LIMITATIONS.md)与[变更记录](CHANGELOG.md)。逐条能力边界、阶段划分与后续计划见[能力总览](docs/AGENTHUB_CAPABILITIES.md)。历史版本条目按原样保留，本预览不改写，也不宣称已正式发布或通过生产级认证。
