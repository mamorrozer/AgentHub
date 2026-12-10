# AgentHub v0.5 安装与日常使用

适用于本分支的 Windows 离线安装流程。Provider 接入是否可执行以各自就绪报告为准；客户端安装或登录成功不等于 Worker 已通过真实验证。许可证未决期间 `publishable=false`。

## 首次安装

1. 将同一个已校验 SHA-256 的安装包解压到新的可写程序目录。保留原安装包和校验结果，不把旧 `.venv` 复制到新安装。
2. 在该目录运行 `install.cmd --check`，确认使用官方 CPython 3.12；需要时通过 `--python "<python312>"` 显式选择解释器。
3. 运行 `install.cmd`。默认仅用随包 `wheels/` 离线安装；安装日志和断点位于 `.af04_state/`。只有显式 `--with-deps` 才使用在线包索引。
4. 运行 `wizard.cmd --client local --mode offline --data-root "<external-data-root>"`。程序和数据必须分离；向导先显示事实，再询问配置，最后明确输入 `yes` 才写入。直接回车、关闭标准输入或 Ctrl+C 都取消。无人值守初始化必须显式使用 `--yes`。
5. 运行 `doctor.cmd --json`，核对环境检查结果；有错误时使用 `doctor.cmd --explain` 查看原因与处理办法。
6. 运行 `start.cmd` 打开本地控制台；不需要自动打开浏览器时使用 `start.cmd --no-browser`。控制台地址以启动输出为准。

`wizard.cmd --dry-run --yes --data-root "<external-data-root>"` 用于只读预览，不创建数据目录、不写配置。可写性提示只根据现有目录权限预测，实际初始化仍可能因 ACL、磁盘空间或并发变化失败。

## 任务与审批

在控制台选择或导入项目，创建任务并核对任务 ID、目标、模板和预期输出。任务初始状态 `RECEIVED` 表示已登记，尚不代表获得执行授权。

人工审批必须在真实 Windows TTY 中由用户本人完成；自动化、网页操作或聊天中的“已批准”不能代替账本中的审批记录。审批完成后，应从相同程序目录和数据根回读 `task-status`；只有审批绑定的任务内容、策略、输入、项目身份和授权纪元均匹配且尚未过期，才可执行。

日常只读回查入口：

```text
agenthub-admin.cmd task-show <task-id> --json
agenthub-admin.cmd task-status <task-id> --json
agenthub-admin.cmd task-result <task-id> --json
agenthub-admin.cmd task-history <task-id> --json
agenthub-admin.cmd task-export <task-id> --json
```

执行状态以账本为权威；导出会重新校验产物摘要。合成任务只验证测试 Worker 流程，不能作为真实 Gemini/Codex 执行证据。真实 Provider 未就绪时保持 BLOCKED，不通过删除隔离或授权门禁启用。

## 日常启停与恢复

`start.cmd --status` 查看本安装的版本、数据根和实例。重复启动应复用健康实例；`stop.cmd` 只处理身份匹配的本安装控制台，不杀死其它安装或占用同端口的外部程序。停止前先确认没有正在执行的任务；停止服务不等于撤回任务，也不应被当作执行完成的证据。

普通停止、重启与只读状态检查不应改变已持久化的审批。任务内容变化、审批过期、授权纪元变化或真实恢复操作会使旧审批不可用于新的执行；原历史证据仍保留。

备份/恢复使用 AF05 的快照、摘要校验和恢复流程；先停止所有针对该数据根的写入者。恢复会显式撤销授权纪元，用户需按恢复后的实际内容重新授权。不要复制旧纪元文件、补写审批或把备份里的旧审批迁移成新授权。运行器的等待超时也不应对用户正在等待审批的数据根自动做恢复。

## 常见故障

| 现象 | 处理 |
|---|---|
| `E_ARGUMENT_VALUE_MISSING` | `--python` 或 `--port` 缺少参数值；查看对应入口的 `--help`。此次未开始安装或启动。 |
| `E_PORT_INVALID` | 指定 1 至 65535 的整数；例如 `wizard.cmd --port 8781`。此次未写配置。 |
| `E_CANCELLED_BY_USER` | 向导已取消；正常交互需明确确认，无人值守使用显式 `--yes`。 |
| `E_WHEELS_MISSING` | 从已校验的相同安装包恢复 wheels；不要临时降低依赖或解释器检查。 |
| 安装中断 | 修复实际原因后运行 `install.cmd --resume`。现有 venv 可以复用，锁定依赖每次重新离线复核，旧成功断点不会跳过新环境中的依赖安装。 |
| `.venv` 损坏 | 确认无进程占用后用 `install.cmd --fresh` 重建；旧目录会被保留为 `.venv.previous-*`，不复制其它机器的环境。 |
| 数据根版本或授权纪元错误 | 保留现有数据，先走 AF05 inspect/preflight；不要通过反复运行向导或手工编辑元数据强行放行。 |
| 端口被其它程序占用 | 使用空闲端口或确认占用者，禁止结束不属于本安装的进程。 |

需要支持时运行 `diagnose.cmd --copy` 生成脱敏诊断；分享前仍需人工核对内容。测试日志、数据根、备份及诊断产物不应提交到功能分支。

运行时 doctor 默认仅扫描本安装根内的 MCP 配置，避免将共享父目录中其它安装的绑定误归给当前安装。需要诊断外部配置时，在当前维护会话显式设置 `AGENTHUB_MCP_CONFIGS` 为所选文件；不修改用户全局配置，也不默认继承父目录配置。本安装内的错误、失效和跨根绑定仍会被报告。

## Provider 预览执行

Gemini/Antigravity 与 Codex 使用相同 Host Broker，但必须由用户明确选择 Provider 和模型。Codex 在配置中已启用，但 `real_mode=false` 且 `auto_dispatch_candidate=false`，因此不会自动路由；Antigravity 默认禁用。在线额度默认仍为 0。

`LOCAL_TRUSTED_OWNER` 只用于本人监督的本地预览：使用 Windows DPAPI 保护本机密钥，要求真实本地 TTY 确认、明确的一次性用户预算和明确授权的项目目录，并用 Job Object 管理进程树。该模式**不是安全沙箱**，不提供文件系统或网络隔离，也不能标成 `PRODUCTION_ISOLATED`。

`REAL_LOW_PRIVILEGE` 生产模式在独立密钥、执行身份、文件系统与网络边界、Host READY Attestation、完整 Launch Fact 校验以及进程恢复全部具备并通过验收前必须保持 BLOCKED。不得为测试而修改 Windows 账户、ACL、防火墙或服务权限。

为准备未来的真实模型验证，先阅读 [Provider 配置指南](V05_REAL_PROVIDER_DEPLOYMENT_GUIDE.md) 和 [单次验证计划](V05_REAL_VALIDATION_PLAN.md)。`provider-setup.cmd verify-plan` 仅创建隔离合成项目和禁用配置，不批准额度、不发起模型调用。Gemini 与 Codex 各需要用户单独批准最多 1 次调用；调用前由本人在本地 TTY 确认，重试策略为 `FORBIDDEN`。发现阶段不会调用 `codex login status`、读取或复制 CLI 登录凭据；在实际获批调用前认证状态保持 `UNVERIFIED`。

## 候选包安装验收

已冻结候选 `0.5.0-preview-candidate` 的 SHA-256 和逐项安装/启停证据记录在 `V05_INTEGRATION_RESULTS.json`。安装、doctor、启动、重复启动、浏览器双标签和停止检查通过；验收器按 `PARTIAL_NO_TTY` 返回，因为它不代替真人 TTY 审批。任务执行与真实 Gemini/Codex 调用均为 `NOT_RUN`。
