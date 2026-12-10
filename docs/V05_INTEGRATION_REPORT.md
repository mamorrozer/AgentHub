# AgentHub v0.5 三分支整合报告

## 结果概览

从 R1 基线整合出的可安装个人 Preview 已完成；最终分支为 `codex/agenthub-v05-integration-20261210`。Production Host、Provider、Antigravity、全量 Python、Node 子项目和 Offline Hygiene 的最终回归均退出 0。真实模型验证仍为 `NOT_RUN`，生产隔离仍为 `BLOCKED`。

## Git 来源与合并关系

| 来源 | Commit | 整合关系 |
|---|---|---|
| 基线 R1 | `acdcb0f509cfce6b50aec0bc6283d245e3a46917` | 新功能分支起点 |
| A / Production Host | `f1870cdc0e67b83b290bde7aa9fa6af8b03dbc8f` | merge commit `62361af4ade634a9349be38793cd2d8633a765ba`，以 R1 为第一父提交 |
| B / Provider Integration | `def266497e1b5bc6e5acb010165d039c8a96fa66` | merge commit `8115af95a6986a4d0ff6fe7d9c32a8f771fb072c`，在 A 合并后整合 |
| C / Real Providers | `408e54bdcfbc128a436005fb9a7cf115986d8e38` | 对当前 R1+A+B 使用普通 Git 三方合并；共同祖先为 final8 `67f6fe11315812b96a676fc81032583ec70ae683`；普通三方合并提交为 `f30fdd9`（完整 SHA 记录在结果 JSON） |

未在任何来源工作树中改动文件。原始 R1 工作树中 `antigravity/tests/TEST_RESULTS.json` 保留原样；原始 final8、R1 ZIP 与历史证据仍在来源位置。

## B/C 冲突矩阵执行记录

按 Gemini 独立审查矩阵逐文件人工合并，没有用 ours/theirs 覆盖文件：

| 共同修改文件 | 整合决策 |
|---|---|
| `agenthub_workers/base.py` | 保留 Provider 公共调用与结果合同，同时保留 R1 审批、任务身份和安装数据根生命周期；拒绝未经授权的自动路由。 |
| `agenthub_workers/broker_port.py` | 合并 Provider 统一入口与 Host 请求校验；执行层级进入规范化请求摘要。区分 `TEST_ONLY`、`LOCAL_TRUSTED_OWNER` 和 `REAL_LOW_PRIVILEGE`，本地预览不可提升为生产资格。 |
| `antigravity/src/antigravity_worker/discovery.py` | 保留版本与 SHA-256 Pin 校验，Provider 认证保持 `UNVERIFIED` 直到获批调用；发现不会读取登录凭据。 |
| `l01/bridge.py` | 合并统一 Provider 执行入口、Host READY/Launch Fact 绑定、配额结算和产物校验；生产 Host 证据不能由本地声明替代。 |

其余生产 Host、密钥、Attestation、Launch Fact 与生命周期差异在对应模块中按同一安全分层继续整合。无认证的 JSON evidence overlay 未纳入，以免让可伪造本地数据提升执行状态。

## 实际整合范围

- Gemini/Antigravity 与 Codex Provider、可见版本和 SHA-256 Pin、统一 Host Broker。
- 任务授权、额度预留/结算、模型身份和 Usage、取消/超时/异常收敛、进程树生命周期。
- 产物摘要验证与原子回写、JSONL 历史和导出。
- Provider 配置、禁用/待批状态和可解释错误信息；在线预算默认 0。
- Codex 显式启用但 `real_mode=false`、`real_preflight_approved=false`、`auto_dispatch_candidate=false`，不自动路由。
- Codex 发现和状态读取不调用登录状态命令、不打开或复制 CLI 凭据；实际认证状态显示 `UNVERIFIED`。

## 验证记录

最终结果与原始日志 SHA-256 见 `V05_INTEGRATION_RESULTS.json`；日志在工作树根目录相对路径 `../../evidence/agenthub-v05-integration-20261210/final/` 下。首次失败的原始日志也保留在同一 evidence 根目录；结果 JSON 的最终状态只采用修复后的重跑。

最终重跑：Production Host 60/60；Provider Integration 9/9；Real Provider 七个方法 7/7；Antigravity 专项 19/19；安全层、凭据读取边界与注册表 21/21；Python 全量 627 项（622 通过、5 跳过）；N01 8/8；Browser MCP 17/17、Local Bridge 45/45、Unified Tools 15/15；Offline Hygiene 19/19。固定 Browser `node_modules` bundle 在最终检查中存在，未出现 `VENDOR_MISSING`。Provider 分支先前报告的 8 failures / 3 errors 已由集成树重跑覆盖；最终全量回归为零 failures / errors。源码摘要审计日志被错误计入的问题已修复，并新增运行日志摘要和 Offline Hygiene 测试隔离回归。

冻结候选 ZIP `0.5.0-preview-candidate` 的 SHA-256 为 `7be7ff446f2098f24e0e67edb4f5d9002c343f340c4f916100189522e6ca67d7`，清单包含 1610 个文件。解压安装、wizard、安装后 627 项 Python 与 19 项 Antigravity 测试、doctor、启动/重复启动、两标签只读浏览、停止、恢复后重启及最终停止均为 `PASS`。自动化验收整体标记 `PARTIAL_NO_TTY`：任务保持 `RECEIVED`，未发起真人 TTY 审批或任务执行；真实 Gemini/Codex 仍为 `NOT_RUN`。完整检查结果和原始日志 SHA-256 见 `V05_INTEGRATION_RESULTS.json`。

开发机全局 Python 和默认系统临时目录不满足该离线套件的固定依赖与路径策略；最终 Offline Hygiene 在候选安装 venv（包含固定 `cryptography 50.0.2`）和隔离临时根中运行。此前失败尝试的原始日志保留在外部 evidence 目录，不计入最终 PASS。

真实 Gemini 与 Codex 调用均为 `NOT_RUN`；已生成计划在 `V05_REAL_VALIDATION_PLAN.md`，两项预算仍待用户分别批准且需要本人 TTY 确认。`REAL_LOW_PRIVILEGE` 维持 `BLOCKED`。许可证未决时仅作个人 Preview，不能发布为正式 Release。

## 最终提交和远端回读

- 本地原生提交链：A `62361af4ade634a9349be38793cd2d8633a765ba` → B `8115af95a6986a4d0ff6fe7d9c32a8f771fb072c` → C `f30fdd9e30696fb1b159495019db57427784f2ac`；各源 Commit 与共同祖先见上表及结果 JSON。
- 功能分支：`codex/agenthub-v05-integration-20261210`，基线 `acdcb0f509cfce6b50aec0bc6283d245e3a46917`。普通 `git push` 因执行环境没有 GitHub CLI 凭据而无法认证；因此使用已连接 GitHub 服务写入新分支。
- GitHub 首个集成快照 Commit `79402825d88ce225ce6ce0f9c339734cf72c25d7` 的父提交为 R1 基线，tree SHA `dd07aff9697a703adab068e28b9f650e1333970f`，与当时本地完整集成树完全一致。A/B/C 源 Commit 未在 GitHub 上发布，故此远端快照的 Git 历史父链直接从基线开始；A/B/C 原生合并关系保存在本地集成历史并列于本报告。
- GitHub API 回读确认分支 tip、tree SHA，以及 `VERSION.json` 和五份 V05 交付文档的 blob SHA 均与本地一致。记录本次回读的后续文档快照也已提交到同一分支并完成最终回读；未修改 `main`，未 force push，未创建 Release。

## `candidate-bundle-04` 候选包与人工验收前置状态

- 候选 ZIP：`../../evidence/agenthub-v05-integration-20261210/candidate-bundle-04/AgentHub_v0.5.0-preview-candidate.zip`（`version=0.5.0-preview-candidate`、`build_id=v05-integration-20261210-r3`、清单 `1610` 个文件、`1611` 条校验和、SHA-256 `367b44d3a4ebcb6dddc711ac54be5e9a2c9926f7378d766bcd6137622d519db9`）。
- 自动化安装验收（`../../evidence/agenthub-v05-integration-20261210/candidate-bundle-04/installed-acceptance/acceptance.json`）：install、wizard、installed_tests、runtime_doctor、start/start_again、两标签只读浏览器 UI（5 页 8 视图）、stop、可丢弃副本 backup/restore（`AUTHORIZATION_EPOCH_ROLLED_BACK` fail-closed）、重启持久性与 final_stop 全部 `PASS`，整体标记 `PARTIAL_NO_TTY`（`task_approval=NOT_RUN`、`task_execution=NOT_RUN`、`real_providers=NOT_RUN`）。
- 真人 TTY 验收会话（`../../evidence/agenthub-v05-integration-20261210/candidate-bundle-04/human-acceptance/acceptance.json`）：状态为 `WAITING_APPROVAL`，任务 `N02-TC-20261210-124028-FIX0` 处于 `RECEIVED`（`0` 审批、`0` 次执行），待本人在真实 Windows 控制台运行 `approve-task.cmd` 并逐字确认后自动恢复执行。

## `feat/v05-production-host-closure-20261210` 后续软件收口

- **Provider Pin 同步**：经用户授权，将内置 `agy.exe` Pin 从 `1.5.21` 同步至本地已验签（`CN=Google LLC`）的 `1.5.27`（SHA-256 `D9ED57CA40F41B2DF6B063C47691C0BAD0957F95B1CD8C633BE6E463E90F6CD4`），保持严格 fail-closed 校验不变并保留历史 `1.5.20` 记录。
- **Production Host 软件闭环**：在 `agenthub_host` 补齐认证调度协议与 Windows Named Pipe 传输（`dispatch.py`）、文件/网络隔离 canary 资格校验框架（`canaries.py`）、allowlist 输出管道与带 `canary_proof` 的两阶段恢复（`windows.py`）、完整 `READY` 证明/两阶段 `prepare`→`start`→`poll`/`cancel`/`reconcile`/`cleanup` 生命周期与签名 `launch-fact`/`outcome-fact`（`broker.py` / `protocol.py` / `service.py`）。未实际部署独立身份、AppContainer profile、SCM 服务与实测 canary 前，`REAL_LOW_PRIVILEGE` 仍保持 fail-closed `BLOCKED`。
