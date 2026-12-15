# R17-D01 集成地图（Integration Map）

- 生成日期：2026-12-15
- 集成分支：`r17/d01-integration-rc`
- 集成工作树：`D:\AgentHub\dev\r17-d01-integration-rc`（主仓库 `D:\AgentHub\dev\agenthub-final-model-work-20261209`）
- 基线：`723eb9e84ff271f633294bd331ff95234b98eb3f`（`VERSION.json.baseline_id = 723eb9e`）
- 冻结候选：`c2edd6de5f4a09859710035ccd803cec22b6710c`（本地 tag `r17-d01-rc`）
- 统计（`723eb9e..c2edd6d`）：59 个提交；first-parent 32 个，其中 `--no-ff` 合并 20 个

## 1. 集成分支与来源

| 任务 | 来源分支（tip/提交） | 集成方式 / 提交 | 结果 |
|---|---|---|---|
| 基线布局 + A07-R2 深层布局 | `r17/a07-r2`（`de53f5c` 及其祖先 A08 `862b7f8`、A09 `9369151`、A09-R2 `558e4c8`） | `87f3cbe merge(r17/d01): bring A07-R2 deep layout doctor fix` + `scripts/migrate_showcase_layout.py` 迁移提交 `904a37c` | 根目录 `src/`、`adapters/`、`docs/`、`scripts/bin/`，站点 `docs/website/` |
| B05 基线 | `r17/b05-integration` | `876281d merge(r17/d01): integrate r17/b05-integration governance baseline into deep layout` | 账本/治理核心 |
| C01 Recovery Quarantine | tip `5bb5217` | `59609a2 merge ... C01 recovery quarantine (5bb5217)` | 隔离未终态步骤、禁止隔离计划重领 |
| C02 History Identity | `c060f47` | `789ee2d merge ... C02 history identity (c060f47)` | 历史/导出绑定原 task_id |
| C03 Trusted Evidence | `2279cf5` | `049a8df merge ... C03 trusted evidence (2279cf5)` | 宿主 Ed25519 attestation、`REAL_VERIFIED` 不信任调用方自填 |
| B02 Lightweight MCP | `a2398cc` | `463bdd3 merge ... B02 lightweight MCP (a2398cc)` | `Invocation` 宿主 epoch 绑定 C03/F8 要求 |
| B03-R2 Governance MCP job binding | `018d053` | `f02de96 merge ... B03-R2 ... (018d053)` | `agenthub_job_*` 绑定宿主身份 |
| A10-R5 WorkBuddy dual-channel | `fed86ca` | `2c43736 merge ... A10-R5 ... (fed86ca)` | 双通道适配器 |
| D03 WorkBuddy Final Integration | `c800dec`（含 C04 `e77e86e` 与 `workbuddy_cn_canary.py` 冲突消解） | `72cd2b4 merge ... D03 ... (c800dec)` | `cost_boundary.py`、`canary_gate.py`；真实生成仍 `BLOCKED/COST_BOUNDARY_UNKNOWN` |
| C05 Quota Numeric Edge | `981120c` | `f81c132 merge ... C05 ... (981120c)` | 非法数值/损坏配额统一 `UNKNOWN/None/None` |
| D05 Quota Admission | `aed9675` | `989e5c6 merge ... D05 ... (aed9675)` | 未知配额不放行高风险 Advisor；`ADVISOR_QUOTA_UNKNOWN` |
| D02 Quota Consistency | `341727d` | `b1e6b76 merge ... D02 ... (341727d)` | STARTED 事实优先、退款幂等、按 attempt_id 重建 debit |
| D04 Runtime Supervisor | `d0b3169` | `80efa00 merge ... D04 ... (d0b3169)` | 唯一监管器 `src/engine/execution_supervisor.py`；14 条生产阻断保留 |
| B08 Doubao Readiness | `a157d5a` | `324d9b1 merge ... B08 ... (a157d5a)` | 只读就绪文档/路径 |
| B10 Leader Skill | `176ccb7` | `e9604a4 merge ... B10 ... (176ccb7)` | `docs/leader/skills/agenthub-orchestration` |
| A12 Cross-layer Acceptance | `34cc1e3` | `a747c22 merge ... A12 ... (34cc1e3)` | 契约驱动的合成验收套件；F03 后支持外部证据根 |
| B07 Audit | `9d148d9` | `9c4e953 merge ... B07 audit (9d148d9)` | 审计工具与报告迁入 `docs/audit/` |
| D06 Product Layout / Showcase Migration | `da96fd1` | `27b735c merge ... D06 product layout (da96fd1)` + 迁移提交 `904a37c` | 根目录 10 目录 + 16 文件；站点 `docs/website/` |
| **D07 Independent Acceptance** | `r17/d07-acceptance`（`293527a→c650a27→aa4ea37`） | **不合并**；仅作为独立验收工具放到冻结工作树 `audit/r17_d07/`（被本地 `.git/info/exclude` 排除，不进入产品树） | 重新运行于 `c2edd6d`：13 PASS / 6 FAIL（F07） |

## 2. 集成提交（first-parent，自基线起）

```
c2edd6d chore(r17/d01): refresh VERSION.json source_digest after D07 follow-up fixes
7a4ab2c fix(r17/d01): close D07 follow-ups F01, F02, F03 and harden F06
1b1e9c4 chore(r17/d01): recompute VERSION.json source_digest for integrated tree
8dc7ae5 fix(r17/d01): align R17 integration with src product layout and first-run doctor state
27b735c merge(r17/d01): integrate D06 product layout (da96fd1)
904a37c refactor(r17/d01): migrate showcase website to docs/website via D06 migration script
9c4e953 merge(r17/d01): integrate B07 audit (9d148d9)
a747c22 merge(r17/d01): integrate A12 cross-layer acceptance (34cc1e3)
e9604a4 merge(r17/d01): integrate B10 leader skill (176ccb7)
324d9b1 merge(r17/d01): integrate B08 Doubao readiness (a157d5a)
80efa00 merge(r17/d01): integrate D04 runtime supervisor (d0b3169)
b1e6b76 merge(r17/d01): integrate D02 quota consistency (341727d)
989e5c6 merge(r17/d01): integrate D05 quota admission (aed9675)
f81c132 merge(r17/d01): integrate C05 quota numeric edge (981120c)
72cd2b4 merge(r17/d01): integrate D03 WorkBuddy final incl. C04 and A10-R5 (c800dec)
2c43736 merge(r17/d01): integrate A10-R5 WorkBuddy dual-channel adapter (fed86ca)
f02de96 merge(r17/d01): integrate B03-R2 governance MCP job binding (018d053)
463bdd3 merge(r17/d01): integrate B02 lightweight MCP (a2398cc)
049a8df merge(r17/d01): integrate C03 trusted evidence (2279cf5)
789ee2d merge(r17/d01): integrate C02 history identity (c060f47)
59609a2 merge(r17/d01): integrate C01 recovery quarantine (5bb5217)
876281d merge(r17/d01): integrate r17/b05-integration governance baseline into deep layout
87f3cbe merge(r17/d01): bring A07-R2 deep layout doctor fix
（更早为 A07-R2 深层布局迁移提交：5619435、7c29be0、2f3047f、0181219、7808d9a、6a506de 等）
```

## 3. 冲突与集成裁决记录

| 冲突/故障点 | 裁决 | 依据 |
|---|---|---|
| C03 F8（非 TEST_ONLY 必须有 approval_epoch）与 B02 `Invocation` 无 epoch | `Invocation` 由宿主签发 `epoch = "mcp-epoch-"+token`；task authority 与 `HostAttempt.current_epoch` 两侧同时绑定；`TEST_ONLY` 保持 `None` | C03 `2279cf5` 语义 + B02/B06 测试；未放宽门控 |
| B02 磁盘 `QUEUED/RUNNING` 记录被误当活所有权 | `_load_workflow_record` 对 QUEUED/RUNNING 一律 `_historical_workflow(disk)` → `UNCERTAIN/WORKFLOW_OWNER_UNVERIFIED` | B02/B06 语义：磁盘 JSON 只是历史观测 |
| A11（NORMAL）与 C05（损坏数值 UNKNOWN）测试口径 | 数值损坏（nan/inf/负值/>100）→ `UNKNOWN/None/None`；非数值标志（bool/数字字符串）→ 视为 absent 保持 `NORMAL` | C05 `981120c` 为最新数值边界语义；A11 原始断言仅覆盖非法布尔/字符串 |
| B10 技能目录从根 `leader/` 移到 `docs/leader/` | `git mv leader/skills docs/leader/skills`；DocOnlyDiffGuard 改为检查引入 SKILL.md 的提交 diff，allowed 前缀含 `leader/skills/` 与 `docs/leader/skills/` | D06 根目录收口目标；测试意图（仅文档变更）保留 |
| 根目录残留 `audit/` 与 `R17-*.md` 触发发行卫生 MACHINE_PATH | `git mv audit docs/audit`、`R17-A10-R4/R5/D03.md -> docs/audit/`；`release_guard.DENY_PREFIXES` 纳入 `docs/audit`（并移除已迁走的 `R17-A10-R4.md` deny 项）；B08 文档去除本机路径 | `docs/audit` 为内部审计材料，不进发行包；tree 模式 `blocking_total=0` |
| 深层布局残留旧路径（`engine/`、`personal/`、`client_integration/src` 等） | 修复 `personal.core`、`clean_doctor`、`provider_cli`、`key_provider`、`task45_tools`、`token_saver.agenthub_backend`、`agenthub_ux.identity`、`workbuddy_cn_canary`、`n02.history`、`n04_workflows.runtime`，保留旧路径回退 | src/adapters 为当前产品布局；旧回退不删除以兼容历史夹具 |
| D04 `ReplayJournal` 双监管器并发初始化偶发 `readonly database` / `duplicate column facts_json` | `src/agenthub_host/state.py` 初始化对 `locked/busy/readonly` 限时重试（10s），`ALTER TABLE ... facts_json` 容忍 `duplicate column` | 20 次双进程竞争测试由间歇 `[0,1]` 变为 10/10 `[0,0]` |
| D06 展示站点迁移 | 先 `--dry-run`/`--apply` 迁移脚本落位 `docs/website/`，再合并 D06 分支；`VERSION.json` 冲突取本分支 version/build/entry 并补 `src/` 前缀，`source_digest` 由 `scripts/refresh_identity.py --write` 重算 | D06 迁移说明；`showcase_sync.py --check` 与 `verify_pages_build.py` 均通过 |
| `.venv` 与测试数据根 | `.venv` 仅本地忽略文件（不提交）；测试统一 `AGENTHUB_DATA_ROOT_MODE=test` + 仓库外 `AGENTHUB_TEST_DATA_ROOT`，A12 使用外部 `A12_EVIDENCE_ROOT` | 发布卫生门禁把 `.venv` 视为 SHIPPED_VENV；冻结树检查在无 `.venv` 的独立工作树执行 |

## 4. 目录与身份事实

- 跟踪的根目录：10 个目录（`.github adapters config docs scripts src tests tools ui wheels`）+ 16 个文件（`.gitignore AGENTS.md CHANGELOG.md CONTRIBUTING.md LICENSE README.en.md README.md START_HERE.md THIRD_PARTY_NOTICES.md VERSION.json agenthub-mcp.cmd agenthub_data_root.py install.cmd requirements.lock sitecustomize.py start.cmd`）。
- `VERSION.json`：`version=0.6.1-preview-candidate`、`build_id=v061-r17-d01-integration-rc`、`channel=preview`，冻结源码树的 `source_digest=sha256:9be41141080f5eb4cada9310f9f9ae23715cfb45891328b6fac00d9bcb9e7129`、`source_file_count=1682`（与本树 `source_digest()` 计算一致）。
- 发布候选阶段树由 `scripts/build_release.py` 重新写入 `source_origin=release-package` 与阶段摘要，与源码树身份分离（见 `R17_D01_TEST_MATRIX.md` 构建记录）。
