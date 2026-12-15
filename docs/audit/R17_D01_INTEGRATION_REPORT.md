# R17-D01 最终集成与候选版本准备报告

- 日期：2026-12-15
- 角色：最终集成负责人（Integration Lead）
- 仓库：`D:\AgentHub`（主 Git 目录 `D:\AgentHub\dev\agenthub-final-model-work-20261209`）
- 集成分支：`r17/d01-integration-rc`；集成工作树：`D:\AgentHub\dev\r17-d01-integration-rc`
- 冻结候选：`c2edd6de5f4a09859710035ccd803cec22b6710c`（本地 tag `r17-d01-rc`，未 push）
- 候选包：`D:\AgentHub\release\r17-d01-c2edd6d\AgentHub_0.6.1-preview-candidate_r17-d01-c2edd6d.zip`
  - SHA256：`6208df8ac0cc9eec1522f387ee1340d1dc4bef862da36cd249e4a143d43e2383`
  - 阶段树文件数：1751；ZIP 单顶层目录；`release_guard --mode package` 通过
- 真实模型请求：0；未 push；未部署 Pages；未修改真实用户授权/数据根/生产预算

## 1. 结论（先行）

**集成体是干净、可构建、可复测、可冻结的候选（RC），但不是“验收通过 / 可发布”的版本：按任务口径标记 NOT READY。**

| 判定项 | 结果 |
|---|---|
| 独立分支合并为单一可构建树 | 完成（来源见 `R17_D01_INTEGRATION_MAP.md`） |
| 测试可复现 | CPython 3.12.10 全量 `1177 tests OK (skipped=10)`；专项与 A12 全通过 |
| 发行卫生 | tree 模式 `ok=true, blocking_total=0`；package 模式 `ok=true, blocking_total=0` |
| 候选构建与冻结 | 通过，本地 tag `r17-d01-rc` → `c2edd6de5f4a09859710035ccd803cec22b6710c`；ZIP SHA256 已记录 |
| D07 独立验收复跑 | **NOT PASS（有条件）**：13 PASS / 6 FAIL；6 FAIL 全部为 `RESOURCE_NOT_READY`（D07-F07 绑定门禁，仍 BLOCKED） |
| 真实生成/生产隔离 | 仍 `BLOCKED`（D03 `COST_BOUNDARY_UNKNOWN`；D04 14 条生产宿主阻断，隔离等级仍 `LOCAL_PROCESS_ONLY`，不宣称 OS 沙箱） |

因此候选具备“可复核的 RC 资格”，但不具备“已通过独立验收”的结论；6 个依赖合成 provider 的派发/并行验收项未通过，不能写成已验证。

## 2. 集成执行摘要

1. **Phase 0 盘点与地图**：以 `723eb9e` 为基线，在独立分支 `r17/d01-integration-rc` / worktree `D:\AgentHub\dev\r17-d01-integration-rc` 集成；未改动其他 Agent worktree，未使用 `reset --hard` / `git clean -fdx`。完整映射见 `R17_D01_INTEGRATION_MAP.md`。
2. **Phase 2 合并**：按依赖以 `--no-ff` 合并 20 个来源合并（覆盖 C01–C05、D02–D06、A07-R2/A08/A09/A09-R2、A10-R5、B02、B03-R2、B07、B08、B10、A12）。D06 未整分支 cherry-pick，而是先执行 `scripts/migrate_showcase_layout.py` 再合入，并在合入后完成根目录收口（10 目录 + 16 文件）。
3. **集成冲突手工消解**（不做整文件覆盖、不删断言、不关安全门）：
   - C03/F8 与 B02：`Invocation` 宿主签发 epoch 并同时绑定 task authority 与 HostAttempt（TEST_ONLY 保持 None）；
   - B02：磁盘 QUEUED/RUNNING 一律判 `UNCERTAIN/WORKFLOW_OWNER_UNVERIFIED`；
   - C05/A11：损坏数值统一 `UNKNOWN`，非数值标志保持 `NORMAL`；
   - D04：`ReplayJournal` 并发初始化限时重试 + `duplicate column facts_json` 容忍，双监管器竞争 10/10 稳定；
   - 深层布局：`personal.core`、`clean_doctor`、`provider_cli`、`key_provider`、`task45_tools`、`token_saver`、`n02.history`、`n04_workflows.runtime` 等旧路径修复并保留旧路径回退；
   - 文档/审计材料迁入 `docs/leader/`、`docs/audit/`，发行卫生 `DENY_PREFIXES` 纳入 `docs/audit`；`VERSION.json` 由 `scripts/refresh_identity.py --write` 重算。
4. **Phase 3 D07 缺陷修复（test-first）**：
   - **F01**：`provider_cli._codex_gate_for_project` 按项目名/显式 default/单项目解析，无法匹配返回 `PROJECT_UNKNOWN`，不再出现 `ConfigError: unknown project: agenthub`；D07 R02 PASS。
   - **F02**：`l01.bridge._public_result` 只写入已验证产物；失败结果为 `artifacts=[]` 且 `artifacts_state=NOT_COLLECTED`；D07 D02/D05 PASS。
   - **F03**：A12 `harness/runner` 支持 `A12_EVIDENCE_ROOT` 外部证据根，报告路径容错；A12 18 tests OK（13 PASS / 5 PENDING）。
   - **F06**：`clean_doctor.summarize_status` 统一口径：未配置数据根为 WARN + wizard 指引（配置存在后仍按 FAIL 处理）；安装第 5 步与 doctor 均显示 WARN；`wizard --yes --data-root <外部>` 无交互完成，Doctor 转 PASS。干净导出树端到端验证见测试矩阵 §3。
   - **F07（未解除，保留 BLOCKED）**：调查结论见 `docs/audit/r17_d01_d07/FAILURES.md`：MCP 宿主 `host_test_only` 恒 False，合成 pin 无法使 A02 绑定五级门禁成立；要在不改产品 registry/不放松 `resolve_binding` 的前提下支持合成路由，需要产品所有者提供受支持的测试宿主注入能力，或所有者授权一次有界真实调用。本轮两者均未做。
5. **Phase 4 回归**：全量 1177 tests `OK (skipped=10)`；日志与逐项计数见 `R17_D01_TEST_MATRIX.md`。全量 #2 中的 16 个非产品失败已逐项复跑归因为环境原因（子进程缺产品 `PYTHONPATH` 8 项；宿主沙箱批量删除保护拦截测试清理 8 项），补齐环境后通过。
6. **Phase 5 冻结**：在独立 detached 工作树 `D:\AgentHub\dev\r17-d01-freeze`（无 `.venv`，含 vendored `tools/browser/node_modules`）执行：
   - `release_guard --mode tree`：`ok=true, blocking_total=0`；
   - `build_release.py`：`FILES 1751`，ZIP SHA256 `6208df8a…3e2383`；
   - `release_guard --mode package`：`ok=true, blocking_total=0`；
   - `showcase_sync.py --check` 与 `verify_pages_build.py`：通过（11 文件 / 2.5 MB）；
   - D07 rerun：`RESULTS.json.commit = c2edd6de5f4a09859710035ccd803cec22b6710c`，`git_status = []`，13 PASS / 6 FAIL / 0 ERROR，6 FAIL 全部为 F07 `RESOURCE_NOT_READY`。

## 3. 残余阻断与不得宣称事项

- **D07-F07（BLOCKED）**：D01/D03/D04/X01/B01/B02 6 项无法得出 PASS；不能用“绑定门禁收紧所以等同通过”替代验收断言。
- **D03 真实生成**：仍 `BLOCKED / COST_BOUNDARY_UNKNOWN`，没有签署的 cost boundary 与真实预算授权，不得把离线合成测试当作真实 WorkBuddy 生成已验证。
- **D04 运行时监管器**：仍保留 14 条生产宿主阻断；当前是 `LOCAL_PROCESS_ONLY`，不得宣称已实现 OS 沙箱或生产级宿主隔离。
- **展示站点**：`docs/website/status.json` 只作为状态下发；本轮未部署 Pages，不凭 `status.json` 宣称能力已验证。
- **代码签名/证据**：`REAL_VERIFIED` 依赖宿主 Ed25519 attestation 与 24h 有效期；合成证据不会、也不能被表述为 `REAL_VERIFIED`。

## 4. 交付物索引

| 交付物 | 路径 |
|---|---|
| 集成报告（本文件） | `docs/audit/R17_D01_INTEGRATION_REPORT.md` |
| 集成地图 | `docs/audit/R17_D01_INTEGRATION_MAP.md` |
| 测试矩阵 | `docs/audit/R17_D01_TEST_MATRIX.md` |
| D07 复跑输出 | `docs/audit/r17_d01_d07/`（`REPORT.md`、`ACCEPTANCE_MATRIX.md`、`FAILURES.md`、`RESULTS.json`、`SHA256SUMS.txt`、`evidence/`、`transcripts/`） |
| 日志证据副本 | `docs/audit/r17_d01_evidence/` |
| 候选 ZIP（外部） | `D:\AgentHub\release\r17-d01-c2edd6d\AgentHub_0.6.1-preview-candidate_r17-d01-c2edd6d.zip` |
| 候选阶段树（外部） | `D:\AgentHub\release\r17-d01-c2edd6d\stage\` |
| D07 外部证据目录 | `D:\AgentHub\evidence\r17-d01-d07-c2edd6d\` |

## 5. 最终交接表

| 字段 | 值 |
|---|---|
| 集成分支 / Worktree | `r17/d01-integration-rc` / `D:\AgentHub\dev\r17-d01-integration-rc` |
| 集成基线 SHA | `723eb9e84ff271f633294bd331ff95234b98eb3f`（`VERSION.json.baseline_id = 723eb9e`） |
| 冻结候选 SHA（RC tag） | `c2edd6de5f4a09859710035ccd803cec22b6710c`（本地 tag `r17-d01-rc`，未 push） |
| 工作区状态（冻结 SHA 时） | 干净（`git status --porcelain` 为空；`.venv` 被忽略、不入库） |
| 审计文档提交 | 冻结后仅新增 `docs/audit/**` 审计记录与随之重算的 `VERSION.json` 摘要；不改变发布包内容（`docs/audit` 被 `DENY_PREFIXES` 排除），RC tag 仍指向 `c2edd6d` |
| 集成任务数量 | 20 个 `--no-ff` 合并（first-parent），59 个提交自基线（`723eb9e..c2edd6d`） |
| 新增提交数量（相对基线） | 59（含层布局迁移与集成修复；`VERSION.json` 身份重算 2 次） |
| 核心测试 | 目标套件全通过：D07 补丁 11/11、N01/P03/D06/B10 49/49、布局子进程 49/49、临时清理复验 7/7、安装/向导 60/60、A12 18 tests（13 PASS / 5 PENDING） |
| 全量测试 | `Ran 1177 tests in 454.285s; OK (skipped=10)`（CPython 3.12.10，产品 PYTHONPATH，仓库外测试数据根，`rc=0`） |
| 候选 ZIP | `D:\AgentHub\release\r17-d01-c2edd6d\AgentHub_0.6.1-preview-candidate_r17-d01-c2edd6d.zip`（1751 文件，单顶层目录） |
| 候选 ZIP SHA256 | `6208df8ac0cc9eec1522f387ee1340d1dc4bef862da36cd249e4a143d43e2383` |
| 发行卫生 | tree `ok=true / blocking_total=0`；package `ok=true / blocking_total=0` |
| D07 独立验收 | **NOT PASS（有条件）**：13 PASS / 6 FAIL / 0 ERROR；6 FAIL = F07 `RESOURCE_NOT_READY`（BLOCKED） |
| 剩余 BLOCKED | D07-F07（合成 provider 绑定）；D03 真实生成 `COST_BOUNDARY_UNKNOWN`；D04 14 条生产宿主阻断（`LOCAL_PROCESS_ONLY`，非 OS 沙箱） |
| 是否具备 RC 资格 | **具备“可复核 RC（冻结候选）”资格；不具备“验收通过/可发布”结论 → 标 NOT READY** |
| 外部副作用声明 | 未 push；未部署 Pages；真实模型请求 0；未修改真实账户授权、真实用户数据、生产预算；未自动解锁 `COST_BOUNDARY_UNKNOWN`；未把合成证据写成 `REAL_VERIFIED` |
