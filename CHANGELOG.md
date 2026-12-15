# Changelog

本文件记录 AgentHub 对外版本。格式参考 Keep a Changelog；版本号遵循 SemVer 的预览语义。

0.5.x 与 0.6.0 条目依据本地 Git 提交、各次构建写入的 `VERSION.json`、`docs/V05_*`、`docs/V051_INTEGRATION.md`、`docs/V060_PARALLEL.md` 以及独立安装验收证据补齐。仓库没有这些版本的 Git tag，因此条目只写源码提交与构建日期，不写发布日期；本地候选、真实验收与正式 Release 分开记。

## [Unreleased]

- R17-E01 汇聚基线：产品树统一在 `src/` 布局，A12 记账补齐（012/015/016 转为真断言），`engine.plan_store` 支持包导入，产品代码不再经 `src.` 别名重复加载 `n02`。
- 导入结果显示真实就绪状态，未完成时保留表单和恢复入口。
- 任务中心恢复暂存、投递及报告落盘，统一首页区分待审批、待执行和运行中。
- 修复工作台多标签页会话、测试路由和开发协作快照显示。
- 发布检查统一使用 CPython 3.12，并从同一 ZIP 验证清单、干净安装和离线流程。

### R15 首次初始化阻断（未关闭）

- **数据根无法初始化**：`v0.6.1-preview-candidate`（build `v061-r15-785e6d8e`，源码 `785e6d8`）在独立目录安装完成后，`wizard.cmd` 以 `DATA_ROOT_INITIALIZATION_FAILED` / `E_VERSION_UNKNOWN`（`stage=preflight`、`detected_version=null`、`recoverable=false`）退出。安装五步与 `doctor`（6 项检查 PASS）均正常，阻断只发生在第一次写数据根；数据根侧只写入了 `data_root.meta.json`（`agenthub.data-root/1`）。
- **根因位置**：`tools/af05_migration/ahmig/versions.py` 的 `COMPATIBLE_PRODUCTS` 只登记到 `0.6.0-preview-candidate`（另含 `0.5.0` / `0.5.1` 的 preview 与 candidate 拼写），没有 `0.6.1-preview-candidate`。同一份白名单也从未登记 `0.5.2`、`0.5.3`，这两个版本的数据根升级一直只由合成数据验证。
- **状态：未修复，缺陷未关闭**。R16 的 AF-05 任务（分支 `r16/a07-af05-v061`）正在补精确匹配项，截至本条目编写仍是未提交的工作区改动，未跑通、未复验。A07 通过独立验收前，不得把本项记为已修复，也不得宣称 0.6.1 可以沿用或升级旧数据根启动。
- **版本事实源不一致**：源码树 `VERSION.json` 停在 `0.6.0-preview-candidate`（build `v060-r14-parallel`），`0.6.1-preview-candidate` 只由构建期写入包内清单（`build.log` / `manifest.log`）。包身份与源码身份需在使用升级路径前统一。

## [0.6.1-preview] - 2026-12-15

MIT 开源发布候选（`codex/v061-dogfood-and-quota`）：

- **9 工具 MCP 矩阵 & 成本感知自动路由**：提供 `ah_status` / `ah_run_local_check` / `ah_dispatch_task` / `ah_parallel_dispatch` / `ah_workflow_run` / `ah_task_status` / `ah_review_git_diff` / `ah_read_review_report` / `ah_authorize_check`，支持 worktree 并行派单与三级成本路由。
- **真实 Antigravity 额度感知与熔断护栏**：新增 `agenthub_workers/agy_quota.py`（复用钉扎 `agy.exe`、`agy.exe usage --json` 隔离采集与 60s 本地缓存），`ah_status` 暴露 `live_quota`；`model_routing.py` 在 Claude 池 `< 30%` 触发 `ADVISOR_QUOTA_CIRCUIT_OPEN`（支持 `force_override`），Gemini 池 `< 30%` / `< 20%` 建议 `THIN_HUB` / `RECOVERY`；`cmd_workflow_run` 增加 `max_rework_rounds = 3` 返工熔断（`REWORK_CIRCUIT_BREAKER`）。
- **实战边界修复**：修复 `fs_security.assert_no_links_in_chain` 单仓库信任根 `root == target` 误报、`ah_run_local_check` 自动识别项目 `.venv` 可执行文件，以及 `trust_policy.daily_admission` `daily_used` 真实扣减与超限拦截。

## [0.6.0] - 未发布（本地候选；源码提交 2026-12-15）

- **源码**：`2541951`（接入 `agenthub_model_router`、成本感知升级、precheck、severity filter）→ `957f7c5`（额度感知并行派单）→ `a50c781`（AF05 预览升级校验与 staged package guard）→ `b2c2ecf`（取消后先 drain 输出读取器再清理）。分支 `codex/v060-cost-router`，基线 `2541951`，最终 `b2c2ecf`。
- **本地候选**：`v0.6.0-preview-candidate`，三次构建 `v060-r12-957f7c5c` / `v060-r13-a50c7812` / `v060-r14-b2c2ecf3`（R12 / R13 / R14，同一 `VERSION.json` 版本号）。R14 ZIP 为 1652 个清单文件，SHA-256 `17a8fa1fb3a04620ed99924a5084687fc259cb86ef705dbf8a4c4ca56acbdce0`，校验 1653 项。
- **真实验收**：R14 独立安装 + 新数据根，`installation-evidence.json` 记录 10 个安装步骤全 0 退出、`doctor: PASS`、MCP 列出 9 个工具；`regression-evidence.json` 记录主套件 `790` 项 `OK (skipped=5)`、附加 `21 + 22 + 10 + 10` 全通过，合计 **848 通过 / 5 跳过、exit 0**，跳过项均为未配置 Codex CLI 的内置环境条件。
- **正式 Release**：无。未打 tag、未建 GitHub Release，包为本地候选。

### Added

- `agenthub_workers/model_routing.py`：按角色分档选模型（`lightweight` / `balanced_coding` / `review_or_high_risk`），Trust-Root 的 Tier 0/1/2 与 owner lease 仍是不可绕过的最终授权与每日预算权威。
- 第 9 个 MCP 工具 `ah_parallel_dispatch`：只接受已签名 trust-root 覆盖且可自动授权的 Git 项目，同时跑 2–4 个输出互斥的任务并执行 `unittest` / `pytest` 回归；返回 `DRY_RUN` / `CANDIDATE_READY` / `BLOCKED` 三态，候选仅在另一份全新检出上回归，不自动切换原项目分支。用法与边界见 `docs/V060_PARALLEL.md`。
- AF05 对预览版本升级的显式校验（`a50c781`），把同产品判定从单一候选扩为精确白名单，并为分阶段打包守卫补测试。

### Fixed

- 取消后在返回清理流程前排空宿主输出读取器（`b2c2ecf`）。

### 回归记录

- R12 首次全量重跑 `rc=1`（`789` 项，34 failures / 3 errors / 5 skipped），日志同时出现 `VENV_PYTHON_MISSING` 与依赖环境断言失败；R13 在 `.venv` 就绪的目录重跑为 `789` 项 `OK (skipped=5)`、Antigravity `21/21`、`rc=0`；R14 再增至 `790` 项并全部通过。三次结果连同运行环境一并保留，未把 R12 的失败改判为通过，也未逐项归因。

### Boundaries

- 真实 Worker 仍 `NOT_RUN`：Host Trust 未建立、信任根 0 个、Codex Worker 未固定且登录状态未验证；并行派单的双 Worker 链路使用测试替身，日志中的请求数是合成计数。
- 并行回归只支持 Python `unittest` / `pytest`，Git 工作树不提供操作系统级隔离；真实费用节省比例、虚拟机隔离、生产宿主资格均未验收。

## [0.5.3] - 未发布（仅源码提交；2026-12-14）

- **源码**：`c00f9da`（分支 `codex/v053-mcp-ergonomics`）。`VERSION.json` 未提升，仍是 `0.5.1-preview-candidate` / `v051-agy-primary-20261213-r9`。
- **本地候选**：未找到 0.5.3 的候选 ZIP、安装目录或验收记录，按源码提交记录，不按候选包装记录。
- **正式 Release**：无。

### Added

- MCP 工具从 4 个扩到 8 个：新增 `ah_run_local_check`、`ah_dispatch_task`、`ah_workflow_run`、`ah_task_status`，与既有 `ah_status`、`ah_authorize_check`、`ah_review_git_diff`、`ah_read_review_report` 组成首版完整派单矩阵。
- 评审指纹缓存与 Git 上下文扩展（`agenthub_workers/git_context.py`、`agenthub_workers/agenthub_mcp.py`），用于复用未变更的评审输入。
- 根目录 `LICENSE` 改为 MIT；`scripts/release_guard.py` 的 `project_license` 由 `UNRESOLVED_PENDING_OWNER_DECISION` 改为 `MIT`，并新增 `license_file: LICENSE`，官方构建的许可证闸门从"无许可证即拒绝"变为"必须有 LICENSE 文件"。
- 提交信息记为依赖精简；本次改动文件只涉及 `agenthub_workers/*` 与 `scripts/release_guard.py`，未改 `requirements.lock`，精简幅度未独立核实。
- 新增 `tests/test_v053_mcp_ergonomics.py` 回归（471 行）。

### Boundaries

- MIT 声明止于源码 `LICENSE` 与 `release_guard`；`docs/LICENSE_HISTORY.md`、`THIRD_PARTY_NOTICES.md` 仍保留 0.4.x 时期"待所有者选定、需新增 LICENSE"的表述，本文件不改写这两个文档的结论。
- 0.5.3 没有独立安装验收，不能凭此条宣称 0.5.3 已通过验收。

## [0.5.2] - 未发布（本地候选；源码提交 2026-12-14）

- **源码**：`b57ef3d`（`--from-git-diff` 自动上下文与瘦 MCP stdio 服务）→ `d42c9e1`（常驻 trust-root、三级风险/成本授权）→ `5a98f1f`（`workflow --review-only`、超时覆盖、0-token / `UNCERTAIN` 额度、stderr 传播修复）。分支 `codex/v052-agent-ergonomics`。`VERSION.json` 未提升。
- **本地候选**：`AgentHub_v0.5.2-preview-candidate.zip` 两次构建——R10（对应 `d42c9e1`，12:55）与 R11（18:29 构建，晚于 `5a98f1f` 的 18:28 提交），均有独立安装目录，`<DATA_ROOT>\DAILY_MANUAL.md` 记录 build `v052-ergonomics-20261214-r10`。
- **真实验收**：未留存该版本统一验收 JSON / 报告，验收状态只到"本地安装 + 日常使用验证"，不升级为通过。
- **正式 Release**：无。

### Added

- `ah*` MCP 矩阵成形：`ah_status`、`ah_authorize_check`、`ah_review_git_diff`、`ah_read_review_report`，通过 `agenthub-mcp.cmd` 以 stdio 暴露，配置模板见 `config_templates/agenthub_mcp.mcp_config.json`。
- `--from-git-diff` 从改动自动发现评审上下文（`agenthub_workers/git_context.py`）。
- 一次性常驻信任根：`trust-root add / list / remove`，长期有效（无 8 小时过期），子项目自动继承，`--daily-limit` 默认 50，与原 8 小时 Ed25519 工程租约并存且向后兼容。
- 三级风险与成本分层：Tier 0（只读工具与只输出审查报告的跨模型审查）免授权自动放行、Tier 1（信任根内、不触网、不推送的定点改动）免弹窗自动放行并写 `tier_auth_audit.jsonl`、Tier 2（越界路径、符号链接/NTFS Junction 逃逸、重型或未放行模型、超预算、敏感路径、远端推送）强制真实 TTY。

### Fixed

- `workflow --review-only` 未按只评审执行；超时参数被默认值覆盖。
- 0-token 与 `UNCERTAIN` 场景的额度结算错误，新增 `tools/engineering_ops/quota_state.py` 固化状态。
- 子进程 stderr 未传播导致的静默失败。

### Boundaries

- AF05 仍未登记 0.5.2 数据根，升级会被拒绝（`docs/V060_PARALLEL.md` 明示"未登记的 0.5.2 数据根仍会被拒绝"）。
- 无 tag、无 Release；本地安装与 ZIP 保留，但不构成验收结论。

## [0.5.1] - 未发布（本地候选；源码提交 2026-12-12 至 2026-12-13）

- **源码**：`f8e50ac`（面板与 CLI 客户端真实状态同步）→ `122c5d0`（多文件输入与无头易用性）→ `c0fa5dc`（外部工程同步、`authorize`、五阶段 `workflow-run`）→ `1827002`（提升 `VERSION.json` 为 `0.5.1-preview-candidate`，build `v051-agy-primary-20261213-r9`）。分支 `codex/v051-client-integration`，纯本地未推送。
- **本地候选**：R9 `AgentHub_v0.5.1-preview-candidate.zip`，清单 1633 项 / 校验 1634 项，SHA-256 `164b20864ca7514bfa9287e959f37f484cbcb4a221fa75c6943cbe24201995d6`；R8 安装目录原样保留作回滚基线。
- **真实验收（本地安装，整体 `PARTIAL_NO_TTY`）**：核心测试 `748` 项、743 通过、5 跳过；Antigravity 专项 `21/21`。安装、向导、`doctor`（17 OK / 1 WARN 仅真实 VMware 未配置 / 0 FAIL）、启动与重复启动、两标签 8 视图只读浏览（`build_id: v051-agy-primary-20261213-r9`、`source: live`）、停止、可丢弃副本备份恢复（`AUTHORIZATION_EPOCH_ROLLED_BACK` 仍 fail-closed）、重启持久化全部 `PASS`；未审批任务与无 TTY 审批按预期拒绝（`APPROVAL_REQUIRED`）；回环自测 `69/69` 标 `TEST_ONLY`。
- **未验收部分**：`task_approval`、`task_execution`、`real_providers` 均为 `NOT_RUN`，本轮 0 次模型调用。
- **正式 Release**：无。`LICENSE` 当时仍未决，生产隔离 `BLOCKED`。

### Added

- 面板与 CLI 的客户端目录融合数据根 `providers.local.json`、`evidence/runtime/antigravity.json` 与 `owner_leases.json`，修复已钉扎却显示"未安装/合成样本"。
- `agy.exe` 固定为 1.5.29，SHA-256 `1E6BC614F11310A6C6E9C6D643D3309F071D7D9F099E7E24C9007F0FEA59E88C`，发现位置优先 `%LOCALAPPDATA%\agy\bin\agy.exe`；包内不分发该程序。
- `provider-setup.cmd authorize`：0 模型调用签发工程策略、8 小时 Ed25519 租约与额度。
- `provider-setup.cmd workflow-run`：实现 → 本地验收 → 跨家族独立审查 → 可选自动修复 → 终验的五阶段原生编排。
- `--prompt-file` / `--prompt-stdin`，绕开 PowerShell 到 `.cmd %*` 的引号转义；无头 Prompt 自动注入 `[Staged Inputs]` / `[Expected Outputs]` 与读写工具约束。
- 多文件输入保留项目相对路径，并规避不同目录同名文件互相覆盖。

### Fixed

- `agenthub.cmd import --mode link` 的工程不出现在 `agenthub.cmd projects` 与 `resolve()`。
- `agenthub_ux/clients.py` 导入路径错误。

### Boundaries

- `docs/V051_INTEGRATION.md` 记明：本地所有者模式没有文件或网络沙箱，生产隔离资格仍为 `BLOCKED`；预览验收不等于真实模型或正式发布资格。

## [0.5.0] - 未发布（本地候选；源码提交 2026-12-10）

- **源码**：R1 基线 `acdcb0f`（`0.5.0-preview`，build `v05-core-20261210-r1`，分支 `codex/agenthub-v05-usability-20261209`）；三分支整合 A `f1870cd`（生产宿主基座）、B `def2664`（Gemini / Antigravity 与 Codex 供应商接入）、C `408e54b`（本地可信所有者真实运行时），合并提交 `62361af` / `8115af9` / `f30fdd9`，整合树 `c74ffc1`（build `v05-integration-20261210`）。
- **本地候选**：core R1 ZIP `1d941630027804d674866fd1bdcb3b3ef71ac81489733aa5b8575e03e85afd39`（首个冻结 `54fa4065…` 因祖先 MCP 诊断误报撤回并保留）；整合候选 bundle-03 `7be7ff446f2098f24e0e67edb4f5d9002c343f340c4f916100189522e6ca67d7`（1610 清单 / 1611 校验）；bundle-04 `367b44d3a4ebcb6dddc711ac54be5e9a2c9926f7378d766bcd6137622d519db9`（build `v05-integration-20261210-r3`）。
- **真实验收**：源码 `541` 项、536 通过、5 既有跳过、0 失败 0 错误（新增 49 例）；整合全量 Python `627` 项、622 通过、5 跳过；Production Host `60/60`、Provider Integration `9/9`、Real Provider 七个方法 `7/7`（`SYNTHETIC_CLIENTS_ONLY`，`live_calls=0`）、Antigravity `19/19`、安全层与注册表 `21/21`、Browser MCP `17/17`、Local Bridge `45/45`、Unified Tools `15/15`、Offline Hygiene `19/19`。独立安装（解压、向导、安装后测试、`doctor`、启动与重复启动、两标签 8 视图、停止、恢复后重启、备份还原）逐项 `PASS`，整体标 `PARTIAL_NO_TTY`。
- **未验收部分**：`task_approval` / `task_execution` / `real_providers` 为 `NOT_RUN`；真人 TTY 会话停在 `WAITING_APPROVAL`（任务 `RECEIVED`，0 审批 0 执行）；`local_trusted_owner=MOCK_PASS`、`real_low_privilege=BLOCKED`；Production Host `production_outcome=BLOCKED`、`implementation_state=PARTIAL_FOUNDATIONS`、`publishable=false`。
- **正式 Release**：无。未改 `main`、未 force push、未建 Release（`docs/V05_INTEGRATION_REPORT.md`）；`LICENSE` 为 `UNRESOLVED`，仅作个人预览候选。

### Added

- `agenthub_host`：CNG 密钥、Windows Job / AppContainer 生命周期原语、协议与签名 Grant/Replay、认证调度与命名管道传输、文件与网络隔离 canary 资格框架、两阶段 `prepare` → `start` → `poll` / `cancel` / `reconcile` / `cleanup` 与签名 Launch / Outcome Fact。
- `l01` 侧 `provider_discovery`、`host_broker`、`history`、`events` 与统一供应商执行入口，执行层级区分 `TEST_ONLY`、`LOCAL_TRUSTED_OWNER`、`REAL_LOW_PRIVILEGE`。
- 审批可恢复：`agenthub_task_center/lifecycle.py` 让审批观察超时先检查点再停止，恢复时校验身份与纪元，而不是恢复活动根。
- 验收工具重构：`scripts/accept_candidate.py` 重写并新增 `scripts/acceptance_session.py`（验收会话与恢复），安装流程自身隔离。
- 文档 `docs/V05_DELIVERY_GUIDE.md`、`V05_DELIVERY_STATUS.md`、`V05_INSTALL_USAGE.md`、`V05_TASK_LIFECYCLE.md`、`V05_TEST_REPORT.md`、`V05_SECURITY_ACCEPTANCE.md`、`PRODUCTION_HOST_*.md`。

### Fixed

- 首个候选冻结暴露的祖先目录 MCP 诊断误报（R1 收窄默认发现范围，显式外部诊断与陈旧绑定检查仍保留测试）。
- Provider 分支先前的 8 failures / 3 errors 由整合树重跑覆盖为 0 failures / 0 errors。
- 源码摘要审计把运行日志摘要计入的问题，并新增运行日志摘要与 Offline Hygiene 测试隔离回归。
- 内置 `agy.exe` Pin 从 1.5.21 同步到本地已验签的 1.5.27（`CN=Google LLC`），严格 fail-closed 校验不变，历史 1.5.20 记录保留。

### Boundaries

- 无独立身份 / OS 隔离 / 生产 KeyProvider 时不得仅删安全闸启用真实 Worker；真实 Gemini 与 Codex 调用均为 `NOT_RUN`。

## [0.4.2-preview+ad04] - 2026-12-07

Final Hardening（build `v042-20261207-FINAL`），关闭独立复核的 4 项残留：

- **F-02 身份可校验性**：`VERSION.json` 的 `source_digest` 缺失、为空、类型非法、
  格式非法时一律 fail-closed。新增 `version.digest_problem()` 作为单一事实源，
  `runtime_switch` 的 register/activate 与 `runtime_doctor` 都调用它。
  清空该字段不再能关闭完整性检测。
- **F-01 探针目录**：`probe-c` 的编译产物默认落数据根（`<data_root>/probe/af04_cprobe`），
  不再写 `<程序根>/tools/af04_cprobe`；显式 `--target` 落在程序根内直接拒绝并返回
  `PROGRAM_ROOT_WRITE`。程序根只读契约不再被诊断命令破坏。
- **F-03 合成样本死引用**：`ui/core.js` 的 synthetic 分支不再降级到不存在的
  `/data/synthetic-model.json`，改为明确报错；错误页移除「显式加载合成样本」按钮。
  与 `ui/views.js` 早已声明的「正式包不发行合成样本」对齐，未重新启用任何虚假数据。
- **F-04 E2E 误报**：`verify_install.py` 的 API 检查改为带 `l05_session` 的真实断言——
  必须先取 cookie，再要求 HTTP 200 + JSON schema + 关键业务字段（首启项目、
  `mode: live`、8 个视图）。401/403/404 一律判失败，不再把 401 当「鉴权生效」。
- **回归**：新增 `tests/test_ad04_identity_and_probe.py` 19 项；Personal 套件 399 项 OK / 5 skip。

## [0.4.2-preview+ad02] - 2026-12-07

AD02 定向修复（build `v042-20261207-DIGEST-FIX`），回应独立验收 NO-GO：

- **源码摘要与运行期状态分离**：`.af04_state` / `.af04_backup` / `.ahmig` 三个目录、
  `config/panel_port.json`、`config/collab_entry.json`、`config/migration.json`、
  `antigravity/tests/TEST_RESULTS.json`、`client_integration/tests/TEST_RESULTS.json`、
  `tools/local_bridge/config/{demo,projects}.json`，以及 `git worktree` 的 `.git` 文件，
  不再计入不可变源码摘要。`config/` 整体**没有**被放宽：
  `authority_policy.json` / `quota_policy.json` / `worker_policy.json` /
  `clients.n03.json` 仍受保护。
- **runtime_switch 结构化 fail-closed**：漂移时不再抛裸 traceback，改为
  `schema=agenthub.runtime.switch-error/1` 的结构化输出 + 退出码 2；
  拒绝后不写 selector、不激活，原始异常类型与消息保留在 `error` 字段。
- **MCP stdio 编码**：`personal/controller/mcp_server.py` 在写第一行响应前把
  stdout/stderr 固定为 UTF-8，修复中文 Windows 上 GBK 输出破坏 JSON-RPC 通道的既有缺陷
  （该缺陷在原始开发树上同样复现，会让安装态 `run_tests` 无法 EXIT 0）。
- **发行清单可追踪**：`release_guard.py` 新增 `DENY_REASONS`（16 条），构建时强制
  每条 `DENY_PATHS` 必须有分类与原因，否则拒绝构建；`MANIFEST.json` 输出
  `excluded_detail` 与摘要排除表快照。
- **构建可移植**：`clean_k07` 在 `projects.json` 缺失时从 `projects.example.json` 生成，
  干净 checkout 也能打包。
- **验证**：安装态 `run_tests.cmd` EXIT 0（personal 380 OK / 5 skip、antigravity 19/19、
  af05 三套全绿）；安装 → 首启 → 再启 → doctor → runtime_switch → run_tests
  六动作前后 `source_digest` 恒定；`runtime_doctor` 不再报 `SOURCE_MODIFIED`。

## [0.4.2-preview] - 2026-12-06

最终产品收口候选（build `v042-20261206-FINAL-CLOSURE`）：
- **程序根只读契约**：S05/S06/S07/S09 全部可写状态收敛至 `<data_root>`，严禁写入程序目录。
- **首启演示项目**：`v040_bootstrap.py` 自动通过 S03 注册 `v030-demo`（含只读授权、U07、K07、N02 同步），消除首启空项目与孤儿目录。
- **统一控制台真实接线**：移除 `未接入 T01` 与合成扫描/草稿假交互；接入 S03 导入、S02 草稿校验/写入、S06 工程上下文及 S07/S09/AE03 独立工作台直达导航。
- **安全投影与经批准回写**：`GET /api/v040/model` 零写盘并带探测缓存；`_n02_views` 排除密钥/`.git`/`node_modules`/符号链接并支持指纹增量缓存；S03 授权贯穿 S02/S06/N02/回写；新增 `agenthub_integration.writeback` 干跑规划/TTY 确认/冲突检测/备份回滚。
- **测试隔离与门禁**：`run_tests.cmd` 使用独立临时测试数据根并覆盖 `tests/`、`antigravity/tests` 与 `tools/af05_migration/tests`；新增 `tests/test_closure_*.py` 回归套件。
- **发行与安全加固**：补充 `RELEASE_NOTES_v0.4.2-preview.md`、更新文档版本号与路径、加固 L05 下载边界与 S03 `grant-revoke` 审计操作者。许可证仍为 `UNRESOLVED_PENDING_OWNER_DECISION`（仅限内部候选，不公开发布）。

## [0.4.1-preview] - 2026-12-04

技术候选：在 0.4.0-preview 的发行字节上合入安装启动、Registry 并发、报告与禁用状态三个修复，并收紧发行卫生。
不发布、不覆盖 0.4.0-preview 的 Tag 与资产；许可证仍未决定。

### C3 收口（build `v041-20261204-PREVIEW-C3`）

- **六路并发导入一致性**：S03 目录/授权/K07/N02 的一次导入改为在同一跨进程字节锁内提交；临时文件使用唯一名；重复源在锁内明确拒绝 `E_ALREADY_REGISTERED`。六路并发实跑后 catalog / panel registry / K07 / N02 均为 6，且 `v030-demo` 非 S03 工程保留。
- **导入就绪状态**：新增 `consistency`（catalog/registry/grant/k07/n02）与 `READY` / `REGISTERED_NOT_READY` / `REJECTED` 三态；授权投影失败为明确拒绝，不再返回“成功但不可用”。
- **`run_demo` 授权**：demo 项目写入项目级 `worker_policy.json`，local 启用，antigravity/doubao 声明为 `plan_only_clients`；计划可登记在线步骤，执行一律 `PLAN_ONLY_CLIENT`，未放宽任何生产发送权限。
- **产物计数合同**：N02 信封 `artifact_count` 与任务报告共用 `artifact_contract`；以 ledger 为登记权威，跨来源按 `(task, attempt, source, type, path)` 去重，`*.out/*.err/*.log` 作为诊断记录不计入登记。AE02 的 11 vs 13 差异因此被解释为“11 登记 + 2 工程日志”，不是改数字。
- **J02 哈希改写隔离**：恢复 `shutil.copyfile` 分阶段复制路径；复制失败保留 `ARTIFACT_COPY_HASH_MISMATCH`；提交前再次比对 `before` 哈希，关闭“staging 期间被并发改写仍覆盖”的窗口（`PROJECT_ARTIFACT_CHANGED_DURING_CODEX_RUN`）。
- **向导 `--force`**：无显式 `--data-root` 时保留既有数据根，避免“看起来迁移、实际一字节未搬”；换根必须显式传 `--data-root`。
- **停止归属**：`l05_ctl stop` 在 env/config 冲突时枚举声明根，仍只终止命令行与记录均可证明属于本程序根的实例；陌生监听保持退出 6。
- **Local 真实执行**：内置确定性 local worker 直接写项目（含 tests 编写角色），跳过只适用于模型/客户端的通用产物提交，避免把 `tests/` 受保护路径误拒或把本地直写误判为外部改写；模型与外部客户端仍走完整受保护路径、哈希与目录钉住提交。
- **测试**：完整套件 309 例（新增 5 例 C3 回归），红 14（10 FAIL + 4 ERROR），比 C2 的 20 项少 6 项且无新增；剩余红均为外部客户端缺失、测试夹具未登记工程或候选未封包的身份摘要原因，逐项见缺陷关闭矩阵。

### Added

- `tests/test_ad01_digest_contract.py`：向导配置不变性、安装器 `.venv.*` 隔离目录、源码/受保护配置篡改检测（5 例）。
- `tests/test_ad01_launcher_contract.py`：停止链路的归属判定、端口解析优先级、端口释放轮询。
- `tests/test_ad03_report_state.py` 与 `agenthub_task_center/artifact_state.py`：产物状态三源合并与报告契约。
- `panel/n03_panel_config.template.json`、`scripts/refresh_identity.py`、`scripts/render_client_configs.py`、`agenthub_roots.py`。
- `scripts/version_string.py` / `scripts/ah_version.cmd`：横幅版本统一读 `VERSION.json`，不再硬编码 0.4.0。

### Changed

- `scripts/data_root_env.cmd` 改为临时文件捕获；`agenthub-admin.cmd` 派生 N02/工程根/L05/selector；`scripts/agenthub_admin.py` 拒绝时输出 JSON 并 exit 9。
- `start.cmd` 调 `scripts/v040_bootstrap.py`；四个启动器的 runtime selector 统一指向 `<data>\runtime` 目录。
- `start.cmd` / `stop.cmd` / `install.cmd` / `scripts/wizard.cmd`：标题与建议数据根改为读取 `VERSION.json`。
- `scripts/l05_ctl.py` 持久化端口、按命令行归属终止监听；`stop.cmd` 仅在显式固定端口时传 `--port`。
- `agenthub_runtime/version.py` 摘要精确排除 `config/data_root.json`，并覆盖 `.venv.*`。
- `agenthub_project_identity`：读快照走跨进程锁，写者唯一临时名 + 有界重试，并发注册收敛到同一 id。
- `agenthub_task_center`：报告产物数区分登记/存在/校验/缺失/不一致；版本取自 `VERSION.json`，baseline 单列。
- `scripts/build_release.py`、`scripts/release_guard.py`、`scripts/portability_scan.py`：机器路径 0 blocking，不再对 `docs/` 豁免。

### Fixed

- 向导写出数据根后 `status` / `start` 仍 exit 5；`agenthub-admin.cmd task-*` 报 `CONFIG_MISSING`。
- 向导后 `source_digest` 漂移导致误报 `SOURCE_MODIFIED`。
- 并发注册在 Windows 上出现 `E_INIT_FAILED` / WinError 5。
- 精简报告产物数恒为 0；报告把 baseline 当运行版本。
- 在线能力未验证时 codex step 记 `PENDING`，改为 `BLOCKED`（`attempt` 保持 0）。

### Removed

- `testing_studio/tools/snap1_probe.exe`（来源不明）、`personal/controller/cli.py.l04.bak`、`engine/contrib/workbuddy-openapi/`（未接线候选）、`LICENSE_OPTIONS.md`、运行态 `panel/n03_panel_config.json`。

### Not included

- `LICENSE` / `NOTICE`：目标 Apache-2.0，但版权署名与 `upstream/`、`engine/` 权属未确认。
- 导入后自动投影 N02、MCP `get_status` schema 标 required：无任务认领，保持已知未闭合。

## [0.4.0-preview] - 2026-12-03

V02 最终产品集成：把 T01 的 S02–S09 与 T02 的统一界面接到真实后端契约 `agenthub.v040.model/1`，并合入 U07 的 GitHub Issue #1 修复。

### Added

- `agenthub_integration/model.py`：真实契约构建器，统一输出 `source/truth/generated_at/current_project/projects/home/tasks/ai/workspace/testing/dev/settings/services/sections`。
- `agenthub_project_identity`：统一项目身份包（init/resolve/status/list），MCP、Panel、CLI 共用同一 project_id。
- T02 统一界面 `ui/index.html|app.js|core.js|views.js|styles.css|assets/*`：8 个一级导航与 34 个子视图。

### Changed

- `/api/v040/model` 由真实数据根、S03 项目目录、N02 任务账本、S07 运行结果、S09 快照和运行时探针构建；开发 Harness 与 `ui/data/synthetic-model.json` 不作为正式后端，也不随包发行。
- `start.cmd` / `agenthub-admin.cmd` 对 `AGENTHUB_DATA_DIR` fail-closed；首启自动生成 `taskcenter/config/task_center.json`。
- `l05_ctl` 健康检查改为识别 T02 新首页的 `AgentHub` 标记，不再因旧 `L05` 字样缺失而误报启动失败。
- S07 `run_unittest` 在发行包未携带 `tests/` 时记 `SKIPPED`，不再把“无自测目录”误判为任务失败。

### Fixed

- `/api/taskcenter/overview` 500：`project_bridge` 把 projects map 写成 str、配置加载未归一化；现写 Path 并强制 `Path(root)`。
- `/api/l05/testing/*` 双层 envelope，前端读不到真实字段。
- 设置页硬编码“T01 未接入/未挂载”，改为读取 `settings.integration` 真实状态。
- 项目授权 scope 由字符串改为数组，项目页不再显示空白。
- 开发协作页 `[object Object]`、`undefined` 渲染，以及 `conflict_errors` 缺失导致的 `READ_FAILED`。


## [0.3.0-dev] - 2026-12-03

开发版收口包：在 0.2.0-preview 之上合并 P02（客户端真实入口发现 + Controller-only 验收）与 P03（使用层：启动器、使用首页、界面增量），并统一程序版本、运行身份、模块加载路径与外部数据目录。

### Added

- **P03 使用层 `agenthub_ux`**：`/start.html` 使用首页（四步引导：选工作流 → 写目标 → 生成计划 → 本地试跑）、启动/停止/重启/打开、体检清单、项目创建与导入、交付报告；控制台新增「使用首页」入口与 `/api/l05/ux/*` 只读接口。
- `scripts/gen_project_mcp.py` 与 `config_templates/project.mcp.v0.3.0.json`：只写项目级 `.mcp.json` 的 v0.3.0 MCP 模板（带外部数据根，不碰全局配置）。
- `docs/DEPLOY_GUIDE_v0.3.0.md`、`RESULT.json`：本轮部署实测与交付清单。

### Changed

- 产品版本统一为 `0.3.0-dev`：`VERSION.json`、L05 控制台、Panel、使用层一致；Controller 的 `serverInfo.version` 仍是 MCP 协议兼容标签 `1.4.2`（leader 契约要求 `[1.4.2, 2.0.0)`），产品版本经 `initialize` 的 `productVersion` 暴露。
- `agenthub_runtime.profile` 修正 L05 入口为 `app/server/l05_server.py`，并把 `agenthub_ux` 登记为受管组件。
- GitHub UI 优化（commit `6ed13bf`）的 `ui/styles.css` 视觉刷新块与前端口视图参数只移植必要部分，不覆盖 N 系列页面。
- 随包捆绑 `playwright-core` 1.64.0 到 `tools/browser/node_modules`，`install-browser.cmd` 可离线使用。
- 随包捆绑 `wheels\`（`cryptography` 50.0.2 / `cffi` 2.1.1 / `pycparser` 3.12，cp312-win_amd64）：`install.cmd` 默认 `pip install --no-index --find-links wheels`，干净机器无需联网即可装齐引擎依赖。

### Fixed

- **P02 豆包发现缺口**：PATH shim 指向缺失包时，从 `%LOCALAPPDATA%\doubao_cli\app\current\doubao.exe` 解析真实入口，报告 `installed=true` / `APP_ENTRY_RESOLVED`，不再误判 `NOT_INSTALLED`。
- **P02 验收路由旁路**：N03 `acceptance.execute` 不再 `subprocess.run` 直连客户端；计划必须声明 `execution_route=CONTROLLER_L01`，否则 fail-closed（`ROUTE_BYPASS_FORBIDDEN` / `CONTROLLER_ROUTE_REQUIRED`，0 次模型请求）。
- `agenthub_n03.mcp.default_agenthub_root()` 去掉 `<AGENTHUB_LAB>\v020_integration\tree` 硬编码回退，改为包自身所在的程序根，安装后不会指向实验源码目录。
- **安装副本 Local 任务链失败**：旧包默认跳过 `pip install`，缺 `cryptography` 时 `engine/agenthub.py` 在导入阶段即 `ModuleNotFoundError`，N02 任务以 `UNCERTAIN`/`artifacts=[]` 结束；改为随包 wheels 离线安装后，安装副本 35/35 PASS。
- N04.1 共享状态锁统一走 `personal.core`（`STATE_SERIALIZATION = core/1`），`n041_bridge.runtime_patch` 只作未打补丁树的兜底。

## [0.2.0-preview] - 2026-12-03

第二版个人预览候选（尚未公开发布）。以 GitHub `v0.1.0-preview`（commit `bba2163`）为基线，把 L01–L05 整合到统一 Controller、授权与配额账本；不覆盖首发包，不 push GitHub。

### Added

- L01 统一 Worker 注册、授权、配额、执行、会话与产物；L04 多 AI 协作、成本路由、跨进程幂等和失败恢复。
- L02 Workspace / Computer Use 与 L03 Browser / LocalBridge MCP 随包捆绑；L05 八页统一控制台。
- 独立人工审批通道：Panel HTTP grant/approve/reject 固定 `410`，审批只走 `agenthub-admin.cmd` 的真实控制台；并发审批原子幂等。
- `install-browser.cmd`：使用随包 `playwright-core` 1.64.0 一键安装 Chromium，不修改全局 npm 配置。
- `scripts/build_release.py`：构建干净 staging，排除运行态、数据库、预算覆盖、审计、索引、证据，生成 `MANIFEST.json` 和 `SHA256SUMS`。
- M03 四个集成修复进入最终候选：K01 嵌套产物父目录、L01 project-relative inputs 解析、Codex `codex-deep` 别名、K03 `permission_mode/output_format` 注入。

### Changed

- 产品版本从 `v0.2.0-dev` 改为 `v0.2.0-preview`；中英文 README、CHANGELOG、START_HERE、Known Limitations 同步。
- 八页控制台移除无效的 Panel 预算“拒绝”按钮；待审批行只提供“查看 CLI 命令”；服务 `ready_manual` / `ready_mcp` 明确标为“已捆绑·待手动 / 已捆绑·实验性”。
- 默认在线 Worker 关闭、在线预算为 0、文件读取授权为空；首次启动只登记合成示例。

### Fixed

- L03 gateway 配置初始化顺序与 `browserHome` 未定义；demo 改为 Local 合法步骤。
- L05 Windows 锁文件并发审批共享冲突；审批请求不再返回可直接使用的审批码。
- L05 撤销同时作用于核心 `worker_policy.json` 和 K07 PolicyStore，恢复不覆盖撤销后新策略。
- L02 `vmrun` 不再硬编码开发机路径，改为环境变量 / PATH / 标准 VMware 安装路径候选。
- `.cmd` 文件统一 CRLF，修复 `install.cmd` 的 label/block 解析错误。

### Known limitations

见 [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md)。

## [0.1.0-preview] - 2026-12-02

首个本地个人 Preview 候选（尚未公开发布）。基于内部 V1.4.2 集成树（H09 F05 FINAL4 基线）构建，产品名统一为 AgentHub。

### Added

- **四区首发界面**：首页（输入任务）、客户端（查看/配置 AI）、项目（计划/执行/结果/历史）、设置（授权/预算/高级）。
- 首页三步开始引导；目标支持 `；约束：...` 拆分，带约束目标走完整 DAG。
- **一键改为 Local（首发可用）**：把计划全部步骤切到 Local，并自动去掉需要外部客户端的独立审查步骤。
- 客户端「在线验证」列：只有 Local 标记为已验证，其余明确显示「未在线验证」。
- 客户端配置弹窗：显示安装、认证、预算、项目开关与验证证据。
- 设置页：版本、运行区、授权账本、显式 grant（1–5 次，仅 execute）。
- 高级 DAG / 工具注册 / 运行时诊断默认折叠，收入设置页。
- `APP_VERSION = 0.1.0-preview`；GET `/api/settings` 与 POST `/api/settings`（grant）。
- 产物预览、附件下载、SHA-256 校验；路径越界 403、缺失 404。

### Fixed

- **H06 UI 回归**：最新集成树的 `panel/app.js` 只有 896 行、`server.py` 缺 clients/artifact/tune 端点；已把 H06 验证过的 `app.js`、`server.py`、`workbench.py`、`v14/projects.py` 回植，并保留 `started_at` PID 复用防护。
- **相对/绝对项目路径不一致**：API 返回 data-root 相对路径，而会话层按进程 CWD 解析，导致 tune 报「还没有计划草稿」；面板入口统一归一为绝对路径。
- **暂停后恢复不继续**：resume 只清标志、不重启调度，PENDING 步骤永远不动；现在若无存活进程且有 PENDING/RUNNING 步骤，自动重新启动。
- **计划提示子串误判**：「未应用」也包含「已应用」；测试改用精确 DOM 节点判断。
- `requirements.lock` 中的开发机私有 Python 路径已从源码移除。

### Changed

- 产品从内部个人版叙事改为普通用户叙事：默认只暴露四区，专家功能折叠。
- 客户端状态区分「已安装」「已登录」「在线已验证」，避免把历史登录快照当成在线能力。
- Local 支持确定性任务；代码生成步骤可能被能力检查拒绝。

### Experimental

- **Token-Saver**：可开关，首发不承诺任何实际节省比例，也没有可信对照测量。
- 外部客户端适配（Codex / 豆包 / Antigravity / OpenCode / WorkBuddy）：检测与授权账本在工作树内；首发包排除权属未确认的 `client_integration/vendor/task27_src`，因此不保证外部在线派发可用，本轮也未做真实在线验证。

### Security

- 面板默认只监听 `127.0.0.1`，无账号体系，不是多租户服务。
- Local 执行器以当前用户权限运行，**不是安全沙箱**；只执行可信目标。
- 公共构建使用正白名单，排除运行状态、历史会话、证据、日志与私有路径；自动扫描有覆盖范围限制，具体边界见验收报告。

### Known limitations

见 [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md)。

### License

未选择许可证，未附带 `LICENSE`。在权利人确认前按「保留所有权利」处理。第三方来源与分发条件见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
