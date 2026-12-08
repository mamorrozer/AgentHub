# AgentHub

[English](README.en.md) · [已发布版本与历史下载](https://github.com/mamorrozer/AgentHub/releases) · [首次使用](START_HERE.md)

**AgentHub 是面向个人开发者的本地工程协作工作台。** 导入仓库、整理项目上下文、编写任务草稿，在本机批准执行，再用日志、产物和 SHA-256 回查结果。控制台在 Windows 上运行，通过本机浏览器访问。

当前 v0.4.2 Preview 候选仅用于本地验收，没有作为 GitHub Release 发布。项目许可证仍待维护者决定，请勿据此将候选包作为正式发行版转发或再分发。

![Windows 候选版任务中心的演示工程](docs/assets/agenthub-workbench.jpg)

[查看测试工作台的合成回环运行](docs/assets/agenthub-testing.jpg)

## 从项目到结果

| 环节 | 在哪里完成 |
| --- | --- |
| 项目接入 | **项目**页先扫描，再选择只读接入或复制。界面会显示项目是否已经可用于任务。 |
| 任务组织 | **任务中心**校验、暂存、投递草稿，查看队列、执行状态、产物和审批所需信息。 |
| 审批与执行 | **本机终端**显示审批摘要，接受确认后才能运行任务。离线 Local 路径无需模型账户。 |
| 结果与测试 | **任务账本**读取执行结果。**软件测试工作台**运行随包回环示例，生成可核对的报告。 |
| 工程协作 | **开发协作**读取任务分工、补丁、冲突和合并预检快照。 |

## 安装预览版

下载与对应 SHA-256 文件一起提供的 Windows ZIP。安装 **CPython 3.12 x64**，将 ZIP 解压到独立可写目录，在该目录打开 Windows 终端。从命令行指定独立的数据目录，避免把工作状态写进程序树。

```bat
install.cmd
wizard.cmd --client local --mode offline --data-root "%LOCALAPPDATA%\AgentHub\preview-data" --yes
doctor.cmd
start.cmd
```

用启动输出中的地址打开控制台。结束后运行 `stop.cmd`。Browser MCP 需要额外安装 Node.js 22 和浏览器，可通过 `install-browser.cmd` 配置。更多步骤见 [安装与使用](docs/INSTALL_AND_USAGE_zh.md) 和 [MCP 接入](docs/MCP_GUIDE.md)。

首次向导只会自动初始化**全新的空数据根**。选中的目录若已有数据但缺少 AF05 授权纪元，向导会以 `DATA_ROOT_MIGRATION_REQUIRED` 停止并保留数据。按[已有数据根迁移步骤](docs/INSTALL_AND_USAGE_zh.md#已有数据根迁移)先检查、预检和确认快照计划，再执行迁移。不要手工创建纪元文件。

### 第一个任务

1. 在「项目」页导入工程并确认显示「已就绪」。
2. 在「任务中心」写下目标，校验后写入草稿箱。
3. 在真实 Windows 终端运行 `agenthub-admin.cmd task-scan`，再执行 `agenthub-admin.cmd task-approve <task-id>`。先核对终端列出的工程、目标、权限、有效期和审批摘要，再亲自逐字输入确认短语；网页请求、管道输入和测试模式不能替代人工审批。
4. 获准后单独运行 `agenthub-admin.cmd task-run <task-id>`，用 `task-result` 回读结果，并在任务中心核对账本和历史。
5. 回到任务中心读取产物和报告。在测试工作台可单独运行合成回环示例。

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

## 默认权限与当前边界

- 在线 Worker 默认关闭，在线预算默认为零。真实 Provider、生产 Worker 和 Windows VM 隔离还需单独验收。
- Local 执行使用当前 Windows 用户的权限。只接入你信任的工程，并检查每次审批的项目、目标和动作。
- 项目级许可仍待维护者确认。第三方组件的许可证和归属见 [第三方声明](THIRD_PARTY_NOTICES.md)。
- 本地 TTY 审批只确认一次明确任务，不提供操作系统沙箱，也不能抵御同一 Windows 账户下有权运行任意代码的程序。在线 Provider、生产 Worker、Windows VM 隔离和真实浏览器隔离仍需单独验收。详见 [已知限制](docs/KNOWN_LIMITATIONS.md) 和 [变更记录](CHANGELOG.md)。

开发环境和验证命令见 [贡献指南](CONTRIBUTING.md)。
