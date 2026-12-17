# Antigravity Worker 集成与接入指南（面向 WorkBuddy 主负责人）

本文档说明如何将 `<dev-root>\lab\agenthub_v1_parallel\antigravity` 中的 Antigravity 适配器合并接入 `agenthub_v1_personal` 与 `client_integration`。

> 2026-12-10 当前 pin：独立 agy.exe **1.5.27**，SHA-256
> `D9ED57CA40F41B2DF6B063C47691C0BAD0957F95B1CD8C633BE6E463E90F6CD4`。
> 本地签名/模型发现只证明 CLI 与模型名称存在；新 catalog 的四个 Gemini 模型、
> Codex 和 AgentHub Worker E2E 均 **NOT_RUN**。配额/价格 UNKNOWN，auth UNVERIFIED，
> model router 默认关闭，Codex disabled 且 explicit-only。历史 1.5.20 请求记录保留。
> 当前映射、证据边界与后续步骤见
> [provider readiness](../../../docs/GEMINI_CODEX_PROVIDER_READINESS.md)。下列真实请求示例
> 需要另行授权，本轮没有执行。

## 1. 架构概览与复用边界

- **严格复用 TASK28 八方法契约**：`doctor`、`prepare`、`start`、`poll`、`cancel`、`reconcile`、`collect_artifacts`、`cleanup`。
- **严格复用既有 Launch Broker（不另造调度器）**：
  - `AntigravityCliWorkerAdapter` 继承 `agenthub_workers.base.CliWorkerAdapter`，所有进程创建均委托给注入的 `Task27HostBrokerBridge`（Windows Job Object + Ed25519 签发 Grant/Launch Fact）或 `PersonalLocalHostBroker`。
  - `AntigravityLocalSessionAdapter` 复用 `HostLaunchBrokerPort`、`BudgetLedger(max_launches=1)`、`WorkerState`、`manifest`（输入暂存 + 独立 SHA-256 / schema 校验），直接通过已认证的本地 `ConversationService`（Connect HTTP+JSON）创建和轮询会话。
- **零凭据落盘保证**：`ANTIGRAVITY_CSRF_TOKEN` 仅在调用 HTTP 时从进程内存读取，绝不写入 `request.json`、`state.json`、`events.jsonl`、Broker 日志或任何证据目录；`build_antigravity_environment` 显式拒绝 allowlist 中包含 `CSRF`/`TOKEN` 键名。

## 2. 目录结构

- [src/antigravity_worker/](file:///<dev-root>/lab/agenthub_v1_parallel/antigravity/src/antigravity_worker/__init__.py)：核心包（9 个模块）
- [configs/](file:///<dev-root>/lab/agenthub_v1_parallel/antigravity/configs/antigravity.json)：客户端配置、PERSONAL_LOCAL 策略、项目级插件/MCP 模板、工作区 Skills
- [workflows/](file:///<dev-root>/lab/agenthub_v1_parallel/antigravity/workflows/implement_workflow.py)：可复用的实现/测试/审查动态工作流（`run_workflow`）
- [tests/](file:///<dev-root>/lab/agenthub_v1_parallel/antigravity/tests/run_tests.py)：离线单元测试套件与统一测试运行器
- [examples/](file:///<dev-root>/lab/agenthub_v1_parallel/antigravity/examples/live_coding_run.py)：只读探测、合成 Broker 验证、真实认证编码请求验证脚本
- [patches/](file:///<dev-root>/lab/agenthub_v1_parallel/antigravity/patches/PERSONAL_INTEGRATION_SNIPPETS.md)：合并补丁、`MERGE_MANIFEST.json` 与既有文件最小注册片段

## 3. 快速验证命令（使用项目 `.venv`）

```powershell
# 1. 运行全量离线单元测试
<dev-root>\lab\agenthub_v1_personal\.venv\Scripts\python.exe <dev-root>\lab\agenthub_v1_parallel\antigravity\tests\run_tests.py

# 2. 运行只读环境探测
<dev-root>\lab\agenthub_v1_personal\.venv\Scripts\python.exe <dev-root>\lab\agenthub_v1_parallel\antigravity\examples\discover_antigravity.py

# 3. 运行真实 TASK27 Host Launch Broker 合成进程回归（含超时/取消/缺产物）
<dev-root>\lab\agenthub_v1_personal\.venv\Scripts\python.exe <dev-root>\lab\agenthub_v1_parallel\antigravity\examples\synthetic_broker_run.py

# 4. 在 Antigravity 会话环境中运行一次真实认证编码任务（可选传入模型如 flash / pro / claude-sonnet-5-5）
<dev-root>\lab\agenthub_v1_personal\.venv\Scripts\python.exe <dev-root>\lab\agenthub_v1_parallel\antigravity\examples\live_coding_run.py flash
```

## 4. 合并到 `agenthub_v1_personal` / `client_integration`

1. 使用 `git apply --check patches/ANTIGRAVITY_ADAPTER.patch && git apply patches/ANTIGRAVITY_ADAPTER.patch` 将 `src/antigravity_worker/` 整目录合入目标仓库。
2. 按 [PERSONAL_INTEGRATION_SNIPPETS.md](file:///<dev-root>/lab/agenthub_v1_parallel/antigravity/patches/PERSONAL_INTEGRATION_SNIPPETS.md) 中的最小注册片段，在以下三处注册适配器与客户端：
   - `agenthub_workers/adapters/__init__.py`
   - `personal/clients/registry.py`
   - `client_integration/src/client_integration/personal_local.py`
3. 将 [configs/antigravity.json](file:///<dev-root>/lab/agenthub_v1_parallel/antigravity/configs/antigravity.json) 中的 `antigravity-local` / `antigravity-local-claude` 条目合并到部署配置中；若需工作区级 Skill 或项目级 MCP，分别复制到目标项目的 `.agents/skills/` 与 `.agents/plugins.json`。
4. 独立 `agy` CLI 当前工具链配置为 1.5.27；部署时解析可执行路径并核对固定 SHA-256。
   CLI 存在或适配器注册不代表允许执行；仍须满足项目启用、授权、审批及执行验证门禁。
   不要为更新当前工具链而修改历史 `live_request_sent=true` 记录。
