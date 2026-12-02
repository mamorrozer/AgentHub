# AgentHub v0.1.0-preview

AgentHub 是本地优先的个人项目预览版，提供 Panel、项目管理、MCP / CLI 和 Local 确定性任务。当前候选供个人本地使用，尚不是稳定版或公开发行版。

当前 GitHub 候选清除了历史账号快照与运行编号；主要业务验收证据来自清理前的 J05 包。

## 开始使用

需要 Windows 和官方 CPython 3.12 或 3.13。最终候选的独立安装实测使用了 Python 3.12.10。解压后运行：

```bat
install.cmd
wizard.cmd --client local --mode offline
doctor.cmd
start.cmd
```

打开 `http://127.0.0.1:8765`，创建项目并使用支持的 Local 确定性任务。已验证 `requirements` 任务可执行并校验产物；Local 不保证生成任意代码，不支持的步骤会被能力检查拒绝。详见 [快速开始](QUICKSTART.md)。

默认安装不联网；基础 Panel 和已验证的 Local 路径不需要在线模型账号。`doctor.cmd` 会报告缺失的可选依赖。可选依赖的安装方式见 [依赖说明](docs/DEPENDENCY_STRATEGY.md)。

## 能力与边界

- Panel 支持本机项目管理、任务状态及产物预览；高级 DAG 默认折叠。
- MCP Controller 提供 18 个工具；发行版本是 `0.1.0-preview`，兼容的 Controller `serverInfo.version` 为 `1.4.2`。
- 在线 Worker 默认为禁用，在线预算为 0；显式授权也不代表该路径已经完成真实验收。Token-Saver 为实验功能。
- Local 以当前用户权限运行，不提供操作系统沙箱。请仅对可信项目使用。
- F05 结果仍为 BLOCKED，14 类阻断、17 项历史套件未验证；详细范围见 [验收报告](docs/J05_FINAL_ACCEPTANCE_REPORT.md)。

更多边界见 [已知限制](docs/KNOWN_LIMITATIONS.md) 和 [能力矩阵](docs/AGENT_CAPABILITY_MATRIX.md)。

## 权属

项目尚未选定许可证；公开发布前须确认项目源码及第三方材料的权属与分发条件。`client_integration/vendor/task27_src` 未纳入本包，依赖它的外部 Worker 不保证可用。现有第三方记录见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

English: [README.en.md](README.en.md)
