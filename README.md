<div align="center">
  <a href="https://mamorrozer.github.io/AgentHub/"><img width="100%" src="docs/website/assets/img/agenthub-cover.svg" alt="AgentHub · 本地优先的多 Agent 协作工作台"></a>
  <br><strong><a href="https://mamorrozer.github.io/AgentHub/">点击封面，进入 AgentHub 项目主页 ↗</a></strong>　·　<a href="https://mamorrozer.github.io/AgentHub/#walkthrough">体验交互演示 →</a>
  <p>在 Windows 上先跑本地检查，按需授权多个 Agent 执行任务，再逐项核对代码差异、测试和产物。</p>
  <p>
    <a href="docs/START_HERE.md">快速开始</a> ·
    <a href="docs/AGENTHUB_CAPABILITIES.md">能力总览</a> ·
    <a href="docs/INSTALL_AND_USAGE_zh.md">安装指南</a> ·
    <a href="https://github.com/mamorrozer/AgentHub/releases">版本与历史下载</a> ·
    <a href="docs/README.en.md">English</a>
  </p>
  <p>
    <a href="https://github.com/mamorrozer/AgentHub/actions/workflows/release-check.yml"><img src="https://github.com/mamorrozer/AgentHub/actions/workflows/release-check.yml/badge.svg" alt="CI Status"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"></a>
    <img src="https://img.shields.io/badge/Python-3.12-3776AB.svg" alt="Python 3.12">
  </p>
</div>

## 目标架构

<div align="center">
  <a href="https://mamorrozer.github.io/AgentHub/#architecture" title="在项目主页查看双层执行架构">
    <img src="docs/assets/agenthub-architecture.png" alt="AgentHub 目标架构与阶段性能力总览图" width="960">
  </a><br>
  <sub><a href="https://mamorrozer.github.io/AgentHub/#architecture">点击图片查看架构详解 ↗</a>　·　<a href="docs/assets/agenthub-architecture.png">4K 原图</a>　·　<a href="docs/AGENTHUB_CAPABILITIES.md">已验证能力</a></sub>
</div>

## 一个任务，怎么交给 Agent？

> 给串口解析器补一个截断帧的回归测试，保留现有固件行为。

先在本地重放出错的输入，再把允许修改的范围限定到测试文件。拿到候选补丁后，对照文件范围检查差异，分别复跑截断帧和正常帧。

[**交互演示，逐步查看任务记录 →**](https://mamorrozer.github.io/AgentHub/#walkthrough) · 使用示例数据，无需安装。

### 工作台实景

| 任务中心 · 查看范围和进度 | 测试工作台 · 合成回环示例 |
| --- | --- |
| [![任务中心](docs/assets/agenthub-workbench.jpg)](https://mamorrozer.github.io/AgentHub/#walkthrough) | [![测试工作台](docs/assets/agenthub-testing.jpg)](https://mamorrozer.github.io/AgentHub/#walkthrough) |

点击任一截图进入[交互演示 ↗](https://mamorrozer.github.io/AgentHub/#walkthrough)　·　查看原图 [任务中心](docs/assets/agenthub-workbench.jpg) / [测试工作台](docs/assets/agenthub-testing.jpg)

## 从项目到结果

| 01 · 接入项目 | 02 · 整理任务 | 03 · 本机审批 | 04 · 回读证据 |
| --- | --- | --- | --- |
| 扫描仓库，选择只读接入或复制。 | 写下目标，校验后暂存草稿。 | 在 Windows 终端核对摘要、亲自确认，再发起执行。 | 从任务账本回读状态、结果和产物。 |

<!-- SHOWCASE:STATUS:BEGIN -->
**源码候选** `0.6.1-preview-candidate` · `v061-r22-rc3`<br>
**GitHub 公开预览** [v0.6.1-rc.3](https://github.com/mamorrozer/AgentHub/releases/tag/v0.6.1-rc.3) · 2026-12-17
<!-- SHOWCASE:STATUS:END -->

## 快速开始与安装

**第一次安装**请打开 [Windows RC3 下载页](https://github.com/mamorrozer/AgentHub/releases/tag/v0.6.1-rc.3)，选择 `AgentHub-windows-preview-candidate.zip` 和同名 `.sha256`。完整解压后按包内 `START_HERE.md` 操作。GitHub 自动生成的 Source code 压缩包不含完整安装依赖。

**查看开发进度**请读[验收记录](docs/TEST_EVIDENCE.md)。当前候选支持在控制器中断后核对已保存的 Worker 结果。执行结果未知时会保留预算，避免重复派单。真实工程对照尚未证明稳定节省主模型额度。

RC3 包内 MCP 自检脚本使用旧目录。请按下载页说明运行独立补丁，主分支已修正自检和配置生成器。

### RC3 安装示例

以下命令适用于**对应版本的候选 ZIP**，需要 CPython 3.12 x64 和 Windows 命令提示符。历史下载版本有差异。源码仓库的辅助命令位于 `scripts/bin/`。

从旧源码升级时，将 Worker MCP 客户端的启动路径更新为 `scripts/bin/agenthub-mcp.cmd`。Windows 发布包保留根目录入口。

```bat
install.cmd
wizard.cmd --client local --mode offline --yes --data-root "%LOCALAPPDATA%\AgentHub\preview-data"
doctor.cmd
start.cmd
```

1. 在控制台「项目」页导入工程，在「任务中心」写入并校验任务草稿。
2. 在真实 Windows 交互式终端执行 `agenthub-admin.cmd task-scan` 与 `agenthub-admin.cmd task-approve <task-id>` 完成逐字审批。
3. 单独运行 `agenthub-admin.cmd task-run <task-id>` 并用 `task-result <task-id>` 回读产物与账本；结束后运行 `stop.cmd`。

详细安装参数、已有数据根迁移与 Browser MCP 配置见[快速开始](docs/START_HERE.md)与[安装指南](docs/INSTALL_AND_USAGE_zh.md)；MCP 客户端接入见[客户端接入指南](docs/AGENT_INTEGRATION_GUIDE.md)与 [MCP 工具指南](docs/MCP_GUIDE.md)。

<details>
<summary>双层架构（目标架构）</summary>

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

</details>

## 核心能力与当前阶段

三个设计取向是可逐条核对的产品约束：**Local-first**（数据根唯一权威、控制台仅监听 `127.0.0.1`、本机 TTY 逐字审批）、**Cost-aware**（先跑 0-Token 检查、派单默认 `dry_run`、熔断真阻断）、**Evidence-driven**（任务账本唯一登记、产物 SHA-256 校验、`REAL` / `SYNTHETIC` / `NOT_RUN` 三态分栏）。

| 能力 | 用户价值 | 源码进度 |
| --- | --- | --- |
| 主控无关 | Codex、AGY、Claude 可替换 | 接入基础已实现；互换场景待验 |
| 轻量调用 | CLI、MCP、ACP、HTTP 快速派单 | 部分实现；统一入口待验 |
| 完整治理 | 权限、预算、租约、工作区边界 | 基础已实现；生产隔离待验 |
| Local-first | 测试、编译、校验不发起模型请求 | 已实测 |
| 低成本资源池 | 国内/国际 WB、豆包协同 | 接入与验收中 |
| 智能路由 | 任务能力、额度、成本匹配 | 已实现，策略与真实调用待完善 |
| 实时额度 | 观测供应商额度和熔断姿态 | AGY 已实测；其他渠道待验 |
| 并行协作 | 独立 Worktree、分工、候选合入 | 代码已实现，真实多模型闭环待验 |
| 异步执行 | 持久化任务、状态查询、回收 | 已验证部分中断恢复场景，详见[恢复矩阵](https://github.com/mamorrozer/AgentHub/blob/main/docs/evidence/r21-recovery/README.md) |
| 任务记忆 | 历史、会话、上下文复用 | 基础已实现 |
| 独立验收 | Git Diff、测试、哈希、审查 | 已有验证证据 |
| 异常恢复 | 取消、对账、避免不确定任务重放 | 部分实现；统一生命周期待验 |
| 自主交付 | 单目标到多 Agent 工程交付 | 最终验收目标 |

完整的四档阶段矩阵、Worker 与 Controller 两侧的 MCP 工具清单、三种执行角色（`Local` / `Worker` / `Advisor`）、资源策略与 Roadmap 见[能力总览](docs/AGENTHUB_CAPABILITIES.md)。

## 边界、许可与文档

- **默认离线与成本边界**：在线 Worker 默认关闭且在线预算为零；额度姿态（`THIN_HUB` / `RECOVERY`）仅为建议，真正阻断的是 `ADVISOR_QUOTA_CIRCUIT_OPEN` 与 `REWORK_CIRCUIT_BREAKER`。
- **本机权限边界**：Local 执行使用当前 Windows 用户权限，本机 TTY 审批不是操作系统沙箱，Windows VM 与真实浏览器隔离仍需单独验收。
- **许可与文档**：本项目采用 [MIT 许可证](LICENSE)（第三方组件见[第三方声明](docs/THIRD_PARTY_NOTICES.md)）。开发验证见[贡献指南](https://github.com/mamorrozer/AgentHub/blob/main/.github/CONTRIBUTING.md)，已知限制见[已知限制](docs/KNOWN_LIMITATIONS.md)，版本变化见[变更记录](docs/CHANGELOG.md)。
