# client_integration（个人版主线移植包）

本目录是 TASK30 真实客户端集成成果的完整移植包，独立新增、不改动个人版核心系统。

- `src/client_integration/`：bootstrap、Host launch broker bridge、PERSONAL_LOCAL 策略、任务流水线。
- `vendor/task27_src/`、`vendor/agenthub_workers/`：冻结的上游源码快照，禁止在本包内改写。
- `configs/clients.json`：客户端登记与真实状态；`configs/personal_local.json`：策略。
- `.deps/`：cryptography / cffi / pycparser 本地依赖（不读取任何凭据）。
- `examples/`、`tests/`、`handoff/`、`tasks/`、`patches/`：示例、离线测试、人工交接与合并记录。

测试入口：`python tests/run_tests.py`（离线，不启动真实模型请求）。

## 客户端真实状态（2026-12-01）

- `doubao-cli`：`VERIFIED_REAL_REQUEST`。真实 Host 启动、fact 校验通过、`RESULT_READY`、answer=42、产物 sha256 已核对。exe pin `BD4CEBC2...01AB4`。
- `opencode-cli` / `opencode-cli-b`：`QUOTA_BLOCKED`，免费额度耗尽，不再发送测试请求（配置字段 `real_status` / `status_reason`）。`enabled` 结构保持不变以兼容既有测试。
- `workbuddy-acp`：`ACP_INITIALIZE_UNPROVEN`，保留 `workbuddy-manual` 人工交接。
- `codex`：`DISABLED_BY_TASK`。
- `antigravity`：`PENDING_TASK33` 预留条目，`enabled=false`、`real_mode=false`、`handoff=manual`，尚未登记适配器。

## Antigravity 接入位置（TASK33 承接）

收到 TASK33 的统一 Worker/适配器成果后，无需改动本包源码或其他主线文件，只需在
`configs/clients.json` 的 `clients.antigravity` 条目登记：

1. `adapter_kind`：TASK33 交付的适配器种类标识；
2. `executable` 与 `executable_sha256`：真实可执行文件路径与哈希；
3. 将 `enabled` 置 `true`、`real_mode` 按实测结果置位，移除 `reason_code: PENDING_TASK33`。

同时在 `configs/personal_local.json` 的 `allowed_adapters` 中加入该客户端标识、从
`forbidden` 中移除。适配器实现本体由 TASK33 交付，当前不凭空实现。
