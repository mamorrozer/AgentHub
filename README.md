<div align="center">
  <h1>AgentHub</h1>
  <p><strong>One Leader. Many Agents. Shared Governance.</strong></p>
  <p>一个主控，多种执行资源，一套统一治理体系 —— 把项目上下文、本机审批与结果证据留在本机。</p>
  <p>
    <a href="https://github.com/mamorrozer/AgentHub/actions/workflows/release-check.yml"><img src="https://github.com/mamorrozer/AgentHub/actions/workflows/release-check.yml/badge.svg" alt="CI Status"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"></a>
    <img src="https://img.shields.io/badge/Python-3.12-3776AB.svg" alt="Python 3.12">
    <img src="https://img.shields.io/badge/Local--first-1f6feb.svg" alt="Local-first">
    <img src="https://img.shields.io/badge/Cost--aware-2ea043.svg" alt="Cost-aware">
    <img src="https://img.shields.io/badge/Evidence--driven-8957e5.svg" alt="Evidence-driven">
  </p>
  <p>
    <a href="START_HERE.md">快速开始</a> ·
    <a href="docs/AGENTHUB_CAPABILITIES.md">能力总览</a> ·
    <a href="docs/INSTALL_AND_USAGE_zh.md">安装指南</a> ·
    <a href="https://mamorrozer.github.io/AgentHub/">在线展示页</a> ·
    <a href="https://github.com/mamorrozer/AgentHub/releases">版本与历史下载</a> ·
    <a href="README.en.md">English</a>
  </p>
  <a href="docs/assets/agenthub-architecture.png" title="点击查看 4K 高清原图 (3840×2160)">
    <img src="docs/assets/agenthub-architecture.png" alt="AgentHub 目标架构与阶段性能力总览图" width="960">
  </a>
  <p><sub><strong>说明：</strong>上图为 AgentHub 目标架构与阶段性能力总览（点击可查看 4K 原图），不代表 R17 已完成全部真实验收。未验证功能仍以<a href="docs/AGENTHUB_CAPABILITIES.md">能力总览</a>中的实际阶段为准，不将未验证能力宣称为已完成。</sub></p>
</div>

<!-- SHOWCASE:STATUS:BEGIN -->
**展示状态**（由 `docs/website/status.json` 自动同步，请勿手改）

- 当前开发：`0.6.1-preview-candidate`（preview，构建 `v061-r17-a07-r2`）
- 最近发布：`0.4.2-preview+ad04`（2026-12-07）——0.5.0 及之后均为本地候选，未发布
- 控制台 8 视图 · Worker MCP 9 工具 · Controller MCP 21 工具 · 数据根迁移用例 21/21 · 测试函数 930 项 / 89 个文件（源码统计，非全量执行结果）
- 在线展示页：<https://mamorrozer.github.io/AgentHub/>
<!-- SHOWCASE:STATUS:END -->

> 并行派单与回归见 [V060_PARALLEL](docs/V060_PARALLEL.md) · [MIT 许可证](LICENSE)。包的身份以 [VERSION.json](VERSION.json) 的 `version` / `channel` / `build_id` 为准；历史版本记录保留在[变更记录](CHANGELOG.md)。真实模型验收、正式发布与生产级认证单独记录，本预览不宣称已经完成。**在线展示页：<https://mamorrozer.github.io/AgentHub/>**

## 从项目到结果

| 01 · 接入项目 | 02 · 整理任务 | 03 · 本机审批 | 04 · 回读证据 |
| --- | --- | --- | --- |
| 扫描仓库，选择只读接入或复制。 | 写下目标，校验后暂存草稿。 | 在 Windows 终端核对摘要、亲自确认，再发起执行。 | 从任务账本回读状态、结果和产物。 |

## 双层架构（目标架构）

```mermaid
flowchart TB
    L["Leader · Codex / AGY / Claude / Other"]
    C["Agent Task Contract · 统一任务契约"]
    subgraph P["双层执行模式 · Target architecture"]
        direction LR
        F["Lightweight Dispatch<br/>低风险 · 快速派单 · 结构化返回"]
        G["Governed Execution<br/>写入 · 并行 · 长任务 · 高风险"]
    end
    S["Shared Control Plane<br/>资源发现 · 权限 · 预算 · 调度 · 任务账本<br/>工作区 · 验证 · 审计 · 恢复"]
    T["Transport Adapters · CLI / MCP / ACP / HTTP-SSE"]
    W["Local · WB CN / INTL · Doubao · AGY · Codex · Claude"]
    E["Evidence · Git commit / Tests / Usage / Artifacts"]
    L --> C
    C --> F & G
    F & G --> S
    S --> T --> W --> E
    E --> L
    classDef leader fill:#312e81,stroke:#818cf8,color:#fff
    classDef fast fill:#064e3b,stroke:#34d399,color:#fff
    classDef governed fill:#78350f,stroke:#fbbf24,color:#fff
    classDef core fill:#172554,stroke:#60a5fa,color:#fff
    classDef neutral fill:#334155,stroke:#94a3b8,color:#fff
    class L,C leader
    class F fast
    class G governed
    class S core
    class T,W,E neutral
```

两种模式共享权限、预算与审计；轻量派单不等于绕过权限。Agent Runtime、Model Service 与 Channel 分开管理；原生子 Agent 可以共存，但未经 AgentHub 的操作不自动纳入其治理与用量统计。

## 核心能力与当前阶段

三个设计取向是可逐条核对的产品约束：**Local-first**（数据根唯一权威、控制台仅监听 `127.0.0.1`、本机 TTY 逐字审批）、**Cost-aware**（先跑 0-Token 检查、派单默认 `dry_run`、熔断真阻断）、**Evidence-driven**（任务账本唯一登记、产物 SHA-256 校验、`REAL` / `SYNTHETIC` / `NOT_RUN` 三态分栏）。

| 能力 | 用户价值 | 当前阶段（R17 验收后更新） |
| --- | --- | --- |
| 主控无关 | Codex、AGY、Claude 可替换 | 接入基础已实现；互换场景待验 |
| 轻量调用 | CLI、MCP、ACP、HTTP 快速派单 | 部分实现；统一入口待验 |
| 完整治理 | 权限、预算、租约、工作区边界 | 基础已实现；生产隔离待验 |
| Local-first | 测试、编译、校验不发起模型请求 | 已实测 |
| 低成本资源池 | 国内/国际 WB、豆包协同 | 接入与验收中 |
| 智能路由 | 任务能力、额度、成本匹配 | 已实现，策略与真实调用待完善 |
| 实时额度 | 观测供应商额度和熔断姿态 | AGY 已实测；其他渠道待验 |
| 并行协作 | 独立 Worktree、分工、候选合入 | 代码已实现，真实多模型闭环待验 |
| 异步执行 | 持久化任务、状态查询、回收 | 部分实现；跨会话恢复待验 |
| 任务记忆 | 历史、会话、上下文复用 | 基础已实现 |
| 独立验收 | Git Diff、测试、哈希、审查 | 已有验证证据 |
| 异常恢复 | 取消、对账、避免不确定任务重放 | 部分实现；统一生命周期待验 |
| 自主交付 | 单目标到多 Agent 工程交付 | 最终验收目标 |

完整的四档阶段矩阵、Worker 与 Controller 两侧的 MCP 工具清单、三种执行角色（`Local` / `Worker` / `Advisor`）、资源策略与 Roadmap 见[能力总览](docs/AGENTHUB_CAPABILITIES.md)。

## 工作台一览

| 控制台界面示意 | 任务中心 | 测试工作台 |
| --- | --- | --- |
| ![AgentHub 控制台界面示意](docs/assets/agenthub-console-preview.svg) | ![AgentHub 任务中心界面截图](docs/assets/agenthub-workbench.jpg) | ![AgentHub 测试工作台界面与合成回环示例](docs/assets/agenthub-testing.jpg) |
| 布局与视觉方向示意；不代表所有功能均已通过验收。 | 项目任务、执行状态和结果证据的工作区。 | 合成回环测试示例；不代表在线模型或真实 Provider 执行。 |

## 快速开始与安装

安装 **CPython 3.12 x64**，下载 Windows ZIP 与同名 SHA-256 校验文件，解压到独立可写目录并在终端执行：

```bat
install.cmd
wizard.cmd --client local --mode offline --yes --data-root "%LOCALAPPDATA%\AgentHub\preview-data"
doctor.cmd
start.cmd
```

1. 在控制台「项目」页导入工程，在「任务中心」写入并校验任务草稿。
2. 在真实 Windows 交互式终端执行 `agenthub-admin.cmd task-scan` 与 `agenthub-admin.cmd task-approve <task-id>` 完成逐字审批。
3. 单独运行 `agenthub-admin.cmd task-run <task-id>` 并用 `task-result <task-id>` 回读产物与账本；结束后运行 `stop.cmd`。

详细安装参数、已有数据根迁移与 Browser MCP 配置见[快速开始](START_HERE.md)与[安装指南](docs/INSTALL_AND_USAGE_zh.md)；MCP 客户端接入见[客户端接入指南](docs/AGENT_INTEGRATION_GUIDE.md)与 [MCP 工具指南](docs/MCP_GUIDE.md)。

## 边界、许可与文档

- **默认离线与成本边界**：在线 Worker 默认关闭且在线预算为零；额度姿态（`THIN_HUB` / `RECOVERY`）仅为建议，真正阻断的是 `ADVISOR_QUOTA_CIRCUIT_OPEN` 与 `REWORK_CIRCUIT_BREAKER`。
- **本机权限边界**：Local 执行使用当前 Windows 用户权限，本机 TTY 审批不是操作系统沙箱，Windows VM 与真实浏览器隔离仍需单独验收。
- **许可与文档**：本项目采用 [MIT 许可证](LICENSE)（第三方组件见[第三方声明](THIRD_PARTY_NOTICES.md)）。开发验证见[贡献指南](CONTRIBUTING.md)，已知限制见[已知限制](docs/KNOWN_LIMITATIONS.md)，版本变化见[变更记录](CHANGELOG.md)。
