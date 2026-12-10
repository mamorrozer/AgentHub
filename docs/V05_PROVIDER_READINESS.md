# AgentHub v0.5 Provider Readiness

## Provider 状态

| Provider | 配置 | 本地离线证据 | 真实认证/模型 | 预算与路由 |
|---|---|---|---|---|
| Gemini / Antigravity | 默认禁用；选择后通过本地路径和 SHA-256 Pin 检查 | 7 项 Real Provider 生命周期方法及 19 项 Antigravity 专项测试通过，使用合成客户端 | `UNVERIFIED / NOT_RUN` | 在线预算默认 0；需单独批准最多 1 次；不自动路由 |
| Codex | 显式 enabled；`real_mode=false`、`real_preflight_approved=false`、`auto_dispatch_candidate=false` | 7 项 Real Provider 生命周期方法和 9 项 Provider Integration 测试通过，使用合成客户端 | `UNVERIFIED / NOT_RUN`；发现不读取 CLI 登录凭据 | 在线预算默认 0；需单独批准最多 1 次；不自动路由 |

Provider 离线测试只证明合成接口和宿主生命周期。CLI 可安装、版本匹配或 Pin 成功都不证明登录、模型可用、额度、厂商 Usage 或真实结果。

## 已生成的单次计划

以下计划由 `provider-setup verify-plan` 创建，工作区彼此独立；计划本身不会启用 Provider、批准预算或发起模型调用：

| Provider | 计划文件 | 当前预算 | 调用次数 | 重试 |
|---|---|---|---:|---|
| Gemini / Antigravity | `../../evidence/agenthub-v05-integration-20261210/plans/gemini/verify_plan.json` | `PENDING_SEPARATE_OWNER_APPROVAL` | 最多 1 次 | `FORBIDDEN` |
| Codex | `../../evidence/agenthub-v05-integration-20261210/plans/codex/verify_plan.json` | `PENDING_SEPARATE_OWNER_APPROVAL` | 最多 1 次 | `FORBIDDEN` |

两份 CLI 输出摘要 SHA-256：Gemini `64B29B4D9B05F049417270B46CF51FB6A939173AAC60706BA90C888405A7E921`；Codex `B700FADE11993ED2E7FACD009B9CF3F3BD0CACC214AA88FDC1363E9B9A3B1BDB`。计划报告均为 `live_call_made=false`、TTY 确认为每次调用必需。

## 错误处理与安全边界

用户界面应显示缺少 pin、Host Trust、额度、TTY 确认、认证未知、模型启动失败、取消、超时和产物校验失败的具体错误码与下一步。认证未知不自动补读本地 CLI 凭据；仅在用户单独批准并确认的一次真实调用里观察 Provider 返回。

生产低权限模式状态见 `V05_SECURITY_ACCEPTANCE.md`：`REAL_LOW_PRIVILEGE=BLOCKED`。该结论与本地预览是否可运行分开记录。

## 回归摘要

最终套件计数、退出码、耗时、日志 SHA-256 和 `UNVERIFIED` 项以 `V05_INTEGRATION_RESULTS.json` 为准。Provider Integration 9/9、Real Provider 生命周期方法 7/7、Antigravity 专项 19/19、Python 全量 627 项（5 项跳过）、Offline Hygiene 19/19；所有真实 Provider 客户端均为合成测试。LOCAL owner 离线合成链路通过；这不代表真实 Provider 或生产隔离已验收。
