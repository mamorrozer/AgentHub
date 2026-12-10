# AgentHub v0.5 单次真实 Provider 验证计划

状态：已生成计划；没有发起真实 Provider 调用。每个 Provider 各自最多 1 次模型启动，重试为 `FORBIDDEN`。

## 固定边界

- 使用全新隔离的合成项目；只包含 `src/sample_math.py`、对应单元测试和 `outputs/verify_note.txt` 预期产物。
- `LOCAL_TRUSTED_OWNER` 使用者本人在本地 TTY 授权；该模式不是文件系统/网络安全沙箱，也不能标记为 `PRODUCTION_ISOLATED`。
- Gemini 与 Codex 分别单独批准恰好不超过 1 次执行预算。未获得某个 Provider 的单独批准时，该行保持 `PENDING_SEPARATE_OWNER_APPROVAL`，不得启动。
- 在线额度当前默认 0。计划文件不会批准预算、启用 Provider、探测 CLI 认证或提交模型请求。
- 在预算批准之前，不修改 `verify_plan.json` 中的 `budget_approval`，也不把对应 worker profile 的 `enabled`、`real_mode` 或 `real_preflight_approved` 改为真。
- 一旦真实调用开始，不论成功或失败都不重试；记录实际结果，不以 CLI 安装、版本或 SHA Pin 代替模型证据。
- `REAL_LOW_PRIVILEGE` 当前 BLOCKED，不参与这次本地验证。

## Provider 矩阵

| Provider | 请求模型 | 最大发起次数 | 预算审批 | TTY 确认 | 当前状态 |
|---|---|---:|---|---|---|
| Gemini / Antigravity | `gemini-4-hydrogen-medium` | 1 | `PENDING_SEPARATE_OWNER_APPROVAL` | 每次启动前本人确认 | `NOT_RUN` |
| Codex | `gpt-6.1-sol` | 1 | `PENDING_SEPARATE_OWNER_APPROVAL` | 每次启动前本人确认 | `NOT_RUN` |

## 执行顺序

1. 为所选 Provider 运行 `provider-setup.cmd verify-plan`，使用一个全新的外部临时目录；分别审阅生成的合成项目、模型、项目路径和预算字段。
2. 单独审阅并批准该 Provider 的一次执行额度；不把另一 Provider 的预算授权复用于此项。
3. 使用者本人在 AgentHub 本地交互 TTY 完成 `LOCAL_TRUSTED_OWNER` Host Trust 确认，并检查项目 allowlist、DPAPI 状态、Provider SHA-256 Pin 与运行路径。
4. 使用者仅启用当前这一项计划中的 Provider 与模型，然后在同一合成项目运行一次 `provider-setup.cmd verify-run ... --confirm-live-budget --json`，本人输入屏幕显示的 attempt challenge。
5. 保存完整 JSON 报告、原始进程输出、Task/Host 生命周期、Usage 与预算账本。计算最终 `outputs/verify_note.txt` 的 SHA-256，并回读确认它与报告中的产物一致。
6. 把下表由 `NOT_RUN` 更新为观测到的状态。只执行一个 Provider 后，另一行仍为 `NOT_RUN`，直到其独立审批与确认完成。

## 结果记录模板

每项运行分别记录：`attempt_id`、实际启动时间、请求模型、Provider 报告模型、Task 状态、错误码、Usage 原样结构、预算前/后/消耗/退款、实际调用次数、retry 计数、Host READY 与 Launch Fact 结果、进程树清空状态、每个产物的相对路径/字节数/SHA-256、原始 evidence 文件路径与 SHA-256。未知字段明确记为 `UNKNOWN`；未启动字段记为 `NOT_RUN`。

| Provider | Attempt ID | 报告模型 | 结果 | Usage | 预算结算 | 产物 SHA-256 | 原始报告 SHA-256 |
|---|---|---|---|---|---|---|---|
| Gemini / Antigravity | `NOT_RUN` | `UNKNOWN` | `NOT_RUN` | `UNKNOWN` | `NOT_RUN` | `NOT_RUN` | `NOT_RUN` |
| Codex | `NOT_RUN` | `UNKNOWN` | `NOT_RUN` | `UNKNOWN` | `NOT_RUN` | `NOT_RUN` | `NOT_RUN` |
