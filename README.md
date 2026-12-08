<div align="center">
  <h1>AgentHub</h1>
  <p><strong>面向本地开发项目的个人 AI 协作工作台</strong></p>
  <p>从项目接入、任务草稿到人工审批执行，把上下文与结果证据留在本机。</p>
  <p><code>Windows</code> · <code>Local-first</code> · <code>Preview</code></p>
  <p>
    <a href="START_HERE.md">快速开始</a> ·
    <a href="docs/INSTALL_AND_USAGE_zh.md">安装指南</a> ·
    <a href="https://github.com/mamorrozer/AgentHub/releases">版本与历史下载</a> ·
    <a href="README.en.md">English</a>
  </p>
  <img src="docs/assets/agenthub-console-preview.svg" alt="AgentHub 控制台界面示意" width="920">
  <p><sub>控制台界面示意，用于展示布局与视觉方向；不代表所有功能均已通过验收。</sub></p>
</div>

> **Preview 提示：** v0.4.2 当前候选用于本地预览验收，尚未作为 GitHub Release 发布。真实 TTY 人工审批、任务执行与结果回读的完整业务链仍待人工完成后验收。项目许可证仍待维护者决定，请勿将候选包视为正式发行版或据此再分发。

## 从项目到结果

| 01 · 接入项目 | 02 · 整理任务 | 03 · 本机审批 | 04 · 回读证据 |
| --- | --- | --- | --- |
| 扫描仓库，选择只读接入或复制。 | 写下目标，校验后暂存草稿。 | 在 Windows 终端核对摘要、亲自确认，再发起执行。 | 从任务账本回读状态、结果和产物。 |

## 工作台一览

| 任务中心 | 测试工作台 |
| --- | --- |
| ![AgentHub 任务中心界面截图](docs/assets/agenthub-workbench.jpg) | ![AgentHub 测试工作台界面与合成回环示例](docs/assets/agenthub-testing.jpg) |
| 项目任务、执行状态和结果证据的工作区。 | 合成回环测试示例；不代表在线模型或真实 Provider 执行。 |

## 安装 Preview 版

下载 Windows ZIP，并与同名 SHA-256 校验文件一起保存。安装 **CPython 3.12 x64**，将 ZIP 解压到独立可写目录，在该目录打开 Windows 终端。首次启动时指定独立数据目录，避免把运行状态写入程序目录。

```bat
install.cmd
wizard.cmd --client local --mode offline --data-root "%LOCALAPPDATA%\\AgentHub\\preview-data" --yes
doctor.cmd
start.cmd
```

根据启动输出中的本机地址打开控制台；结束后运行 `stop.cmd`。Browser MCP 需要额外安装 Node.js 22 和浏览器，可通过 `install-browser.cmd` 配置。详细步骤见[安装与使用](docs/INSTALL_AND_USAGE_zh.md)和 [MCP 接入指南](docs/MCP_GUIDE.md)。

首次向导只会自动初始化**全新的空数据根**。选中的目录若已有数据、但缺少 AF05 授权纪元，向导会以 `DATA_ROOT_MIGRATION_REQUIRED` 停止并保留数据。迁移前请按[已有数据根迁移步骤](docs/INSTALL_AND_USAGE_zh.md#已有数据根迁移)检查、预检并确认快照计划；不要手工创建纪元文件。

### 创建并执行第一个任务

1. 在「项目」页导入工程，并确认状态为「已就绪」。
2. 在「任务中心」写下目标，校验后将任务写入草稿箱。
3. 在真实 Windows 交互式终端运行 `agenthub-admin.cmd task-scan`，再运行 `agenthub-admin.cmd task-approve <task-id>`。逐项核对终端列出的工程、目标、权限、有效期和审批摘要，然后亲自逐字输入确认短语。网页请求、管道输入和测试模式都不能替代人工审批。
4. 审批完成后，单独运行 `agenthub-admin.cmd task-run <task-id>`；使用 `task-result` 回读，并在任务中心核对账本和历史。
5. 检查产物与报告。测试工作台中的合成回环是独立测试示例，不等同于真实 Provider 执行。

## 组件如何协作

```mermaid
flowchart LR
    UI["本机浏览器工作台"] --> GW["Loopback HTTP 网关"]
    MCP["MCP 客户端"] --> Controller["Controller"]
    GW --> Catalog["项目目录与上下文"]
    GW --> Ledger["任务草稿与账本"]
    Controller --> Catalog
    Terminal["本机终端与交互审批"] --> Ledger
    Ledger --> Local["授权后的 Local 执行"]
    Local --> Evidence["结果、日志和产物"]
    GW --> Testing["测试与报告"]
    Testing --> Evidence
```

## 权限与当前边界

- 在线 Worker 默认关闭，在线预算默认为零。真实 Provider 和生产 Worker 不在本地 Preview 的默认验收范围内。
- Local 执行使用当前 Windows 用户的权限。只接入你信任的工程，并在每次审批时核对项目、目标和动作。
- 本机 TTY 审批确认的是一次明确任务；它不提供操作系统沙箱，也不能隔离同一 Windows 账户下有权运行任意代码的程序。Windows VM 与真实浏览器隔离仍需单独验收。
- 项目级许可证尚待维护者确认。第三方组件的许可信息与归属见[第三方声明](THIRD_PARTY_NOTICES.md)。

开发环境与验证命令见[贡献指南](CONTRIBUTING.md)；已知限制和版本变化见[已知限制](docs/KNOWN_LIMITATIONS.md)与[变更记录](CHANGELOG.md)。
