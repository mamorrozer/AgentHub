# AgentHub v0.5 安全验收状态

## 当前结论

`LOCAL_TRUSTED_OWNER` 可用于本人监督的个人 Preview；这不是安全沙箱，也不得标成 `PRODUCTION_ISOLATED`。`REAL_LOW_PRIVILEGE` 生产模式当前 **BLOCKED**。没有因本地模式可运行而放开生产门禁。

## LOCAL_TRUSTED_OWNER

| 条件 | 当前实现/证据边界 |
|---|---|
| 本机密钥保护 | Windows 使用 DPAPI；密钥仅在选定 AgentHub data root 下封存。离线测试验证封存、解封与篡改拒绝。 |
| 使用者授权 | 每个 Provider attempt 必须由本人在真实交互 TTY 输入对应挑战。自动化测试只使用 TEST_ONLY harness。 |
| 预算 | 在线额度默认为 0；每次真实调用需要独立、明确的用户额度。验证计划不会增发额度。 |
| 项目范围 | 使用明确授权项目路径及独立合成验证目录。 |
| 进程管理 | Windows Job Object 用于进程树生命周期和取消/超时回收，不是文件系统、网络或账户隔离。 |
| 安全声明 | `LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX`；不声称 `PRODUCTION_ISOLATED`。 |

真实 Provider 调用仍未由用户批准，因此认证、真实模型、真实 Usage 和账单结果为 `UNVERIFIED/NOT_RUN`。

## REAL_LOW_PRIVILEGE

以下生产验收条件当前未齐备，故模式必须拒绝启动：

- 独立生产密钥托管/KMS/HSM Provider；现有 `ExternalProductionKeyProvider` 为 fail-closed。
- 独立低权限 OS 执行身份与可验证的文件系统隔离边界。
- 可验证的真实网络边界。
- 来自受信任 Host 的新鲜、签名 Host READY Attestation。
- 完整校验 Launch Fact 与实际启动参数、目录、环境、身份的绑定。
- 在独立身份下通过的进程生命周期、故障恢复和清理验收。

这些条件没有通过更改 Windows 用户、ACL、防火墙或服务权限来模拟。生产许可/许可证也仍未决；候选只能标记为个人 Preview。

## 凭据边界

Codex 发现只读取可执行文件路径、版本帮助信息和 SHA-256，不调用登录状态命令；认证显示 `UNVERIFIED`。集成过程没有读取或复制 CLI 登录凭据。已批准 Provider 调用若以后返回未认证错误，应原样记录为该次尝试结果，不再重试。

## 测试状态

离线安全回归 21/21、Production Host 60/60、Provider Integration 9/9、全量 Python 627 项（5 项跳过）、Offline Hygiene 19/19 和候选安装结果见 `V05_INTEGRATION_RESULTS.json`。候选安装的无人值守 TTY 审批项保持 `NOT_RUN`；这些结果验证实现与合成流程，不会解除 `REAL_LOW_PRIVILEGE` 的生产阻断。

| 验收项 | 最终状态 |
|---|---|
| 本地 Owner 合成执行与生命周期 | `MOCK_PASS`；DPAPI/Job Object 使用本机实现，Provider 协议为合成客户端 |
| Gemini/Codex 真实模型与 Usage | `NOT_RUN` |
| REAL_LOW_PRIVILEGE 生产隔离 | `BLOCKED` |
| 正式发布许可 | `UNRESOLVED` |
