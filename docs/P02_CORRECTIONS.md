# P02 对 N03 的两处修正

本文件由 P02（`<AGENTHUB_LAB>\v030_deployment\P02_clients`）在 N03 交付后追加，
用于修正两处会在部署阶段造成误判的缺口。原始文件备份在
`P02_clients\patches\orig\`，补丁在同目录 `*.patch`。

## 1. 豆包发现缺口

**原行为**：`doubao` 的 PATH shim 指向缺失的 `@bytedance/doubao-cli`，N03 因此输出
`installed=false / readiness=NOT_INSTALLED`，把已安装的真实 CLI 报成不存在。

**修正**：`config/clients.n03.json` 增加 `%LOCALAPPDATA%\doubao_cli\app\current\doubao.exe`；
`inventory.app_candidate()` 在 PATH 候选全部不可用时，从安装路径解析真实 exe，仍做
SHA-256 与 `--version` 探测；`credentials.doubao_provider()` 使用同一路径表。

**结果**：`installed=true`、`version=2.38.2`、`selection_reason=APP_ENTRY_RESOLVED`、
`readiness=INSTALLED_ONLY`；`shim_status` 仍如实保留 `BROKEN`。

## 2. verify run 路由旁路

**原行为**：`acceptance.execute()` 在拿到批准文件后直接 `subprocess.run(claude -p ...)`
或 `codex exec ...`，绕过 Controller、L01 与 `personal.authorization` 预算账本。

**修正**：计划中声明 `execution_route=CONTROLLER_L01` 与 `route_bypass_forbidden=true`；
`execute()` 在 argv 校验之后立即 fail-closed：

- `execution_route != CONTROLLER_L01` → `ROUTE_BYPASS_FORBIDDEN`
- 正常计划 → `CONTROLLER_ROUTE_REQUIRED`，返回计划 argv 供 Controller 调度参考，
  但 `executed=false`、`model_requests=0`，不再产生任何客户端进程或验收证据文件。

真实运行改由 `agenthub_create_task` → `agenthub_dispatch_batch` → `agenthub_get_status`
经 Controller 与 L01 执行；预算仍由 `personal.authorization` / L01 reservation 掌握。

## 回归

- N03 原有 39 项测试：全通过（修改后重跑）。
- P02 新增 5 项回归（豆包发现、版本探针、路由声明、拒绝直接 spawn、拒绝显式旁路）：
  全通过，日志 `P02_clients\evidence\p02_tests.log`。
