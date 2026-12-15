# R17-E01 核心汇聚与集成报告

- 角色：R17-E01 Core Convergence & Integration Lead
- 分支：`r17/e01-convergence`
- Worktree：`D:\AgentHub\dev\r17-e01-convergence`
- 产品基线：`c2edd6d`（冻结候选，tag `r17-d01-rc`）
- 分支起点：`8312327`（= `c2edd6d` 的产品代码 + D01 审计记录 + 摘要刷新）
- 审计参考：`r17/final-core` 的 `ccebd62` / `dfc1551` / `50638ee` / `a4ad3de` 与 `docs/audit/` 全套材料
- 约束：未 push、未改真实安装/预算/账户授权/冻结 tag、未调用真实 Provider、Python 3.12.10、独立测试数据根、根目录 26 项布局不变

---

## 1. 结论

**唯一权威基线 = D01 的新布局产品树 + final-core 四项提交中「D01 尚未具备」的语义。**
不是把旧布局分支合进来，而是逐条判定语义归属后重建。

三条判断：

1. **D01 是产品语义超集，不是快照集合。** 它把 B01/B02/B03/B06/C01/C02/C03/C04/C05 全部合入 `src/` 布局，并额外有 D02（预算一致性）、D04（监督器接线）、D05（额度准入）、D06（产品布局）、治理作业层。final-core 的 21 个提交里，4 个是它独有的修复；其余 17 个是共享 SHA 的合并/记账提交，内容在 D01 以同等或更强形式存在。
2. **final-core 的真实增量是 4 个修复提交里的 4 条语义 + 3 个记账/文档修正**，其中 2 条语义 D01 已用更强的机制独立解决（F3 启动拒绝、可信证据），2 条是 D01 真缺的（A12 记账、命名空间导入）。
3. **A12 数字差异不是能力差异，是记账差异。** final-core 16 PASS / 2 SKIP；D01 13 PASS / 5 PENDING。差的正是 `012/015/016`（能力早已在 D01 代码里，但 A12 contract 仍写着「未合入」）与 `013/014`（真未证明）。汇聚后 16 PASS / 2 PENDING，且 012/015/016 是**真断言**，不是把 PENDING 改成 PASS。

---

## 2. 谱系事实

```
723eb9e (r17/b05-integration)  ← merge-base
├── r17/final-core        3c7171d   旧布局（根级 agenthub_orchestration/、l01/、engine/），21 个提交
└── r17/d01-integration-rc 8312327  新布局（src/、adapters/、docs/website/），46 个提交
```

两套成果**互不为祖先**：`git merge-base` 落在 723eb9e；D01 侧从 723eb9e 起 46 个提交，final-core 侧 21 个。

两边共享同 SHA 的底层修复（说明它们同源、不是重复劳动）：

| 共享提交 | 内容 | 两侧 |
|---|---|---|
| `5bb5217` | C01 quarantine 栅栏 | 都有 |
| `c060f47` | C02 历史身份绑定 | 都有 |
| `e77e86e` | C04 WorkBuddy 一次性授权加固 | 都有 |
| `981120c` | C05 额度数值边界 | 都有 |
| `9d148d9` | B07 审计报告 + 回归 | 都有 |
| `34cc1e3` | A12 跨层验收套件 | 都有 |
| `176ccb7` | B10 Leader 编排 Skill | 都有 |
| `a157d5a` | B08 Doubao 就绪 | 都有 |
| `fed86ca` | A10-R5 WorkBuddy 双通道适配器 | 都有 |
| `a2398cc` | B02 轻量 MCP 工作流状态 | 都有 |
| `018d053` | B03-R2 治理作业绑定 | 都有 |

D01 独有且 final-core 没有的：C03 可信证据（`2279cf5`）、D02 预算一致性（`341727d`）、D04 监督器（`d0b3169`）、D05 额度准入（`aed9675`）、D06 产品布局（`da96fd1`）、D03 成本边界（`c800dec`）、布局迁移与首启 doctor（`8dc7ae5`）、D07 收尾（`7a4ab2c`）。

final-core 独有：`ccebd62`、`dfc1551`、`50638ee`、`a4ad3de` 四个修复提交，及其前后的摘要/证据提交（`9b2ca0f`…`3c7171d`）。

---

## 3. 五个语义域的判定

| 语义域 | final-core 做法 | D01 做法 | 判定 |
|---|---|---|---|
| 预算结算 | `dispatch._daily_refund_decision` 依赖 `_launch_fact()` 布尔事实 + 正向用量 | L01 `settle(start_outcome=…)` 产出 `billing_disposition`，dispatch 以结算为权威，另有 `daily_refund_eligible` / 零token 白名单 / pre-gate 分支 | **保留 D01**（更强：结算对象携带处置枚举，不靠调用方布尔） |
| 启动事实 | `_launch_fact()` 检查 `launch_started`/`pid`/`job_id`/`start_receipt` | `_public_result` 计算 `launch_started`/`launch_verified`，bridge 记录 `start_outcome`（REFUSED / ACK_LOST / STARTED） | **保留 D01**（三态而非布尔；ACK 丢失与明确拒绝可区分） |
| 可信证据 | HMAC 自签 attestation，绑定 identity/status/evidence 摘要 | C03：宿主 Ed25519 签名执行证据，绑定 identity/project/status/artifacts，公钥来自宿主信任库 | **保留 D01**（密码学签名 + 宿主身份，非共享密钥） |
| 恢复隔离 | `quarantine_expired` 栅栏 + A12-016 真库断言 | C01 同一实现 + D04 监督器接线 + 产品级回归 | **保留 D01**，补 **命名空间导入**（否则 `engine.plan_store` 不可导入） |
| MCP 工作流所有权 | `_load_workflow_record` 只信宿主事实；磁盘 QUEUED/RUNNING 一律历史化 | 已含同一修复（B02 冲突期落地），并有 `WORKFLOW_STATE_WRITE_FAILED` / `WORKFLOW_OWNER_UNVERIFIED` 双原因码 | **保留 D01**，补 `_uncertain()` 反重放字段 |

结论：五个域里 **4 个 D01 已用更强机制覆盖**，1 个（恢复隔离的导入面）D01 有真实缺陷。

---

## 4. 四项 final-core 提交的逐条处置

| 提交 | 语义 | D01 现状 | 处置 |
|---|---|---|---|
| `ccebd62` F3 | 适配器明确拒绝且无启动事实 → 释放预留，结算 BLOCKED/FAILED | D02 `_explicit_start_refusal()` + `gate.settle(start_outcome="REFUSED")`，语义等价且区分 ACK 丢失 | 不移植；B07 F3 回归在 D01 通过 |
| `ccebd62` F8 | 非 TEST_ONLY 必须有非空且匹配的 epoch | 合同层 `validate_task_contract` 直接 `APPROVAL_EPOCH_REQUIRED`，执行器再兜一层 | 不移植（更早失败）；审计回归改为接受合同层拒绝 |
| `ccebd62` attestation | `REAL_VERIFIED` 必须带签名证据 | C03 宿主签名证据，A12-005B 已在 D01 通过 | 不移植（机制更强） |
| `dfc1551` A12 记账 | 012/015/016 从 PENDING 改为可执行断言 | 能力已在代码，contract 仍写「未合入」 | **移植**（重写为对 D01 语义的真断言） |
| `dfc1551` Leader Skill | 反映已接通的真实双层 MCP | D01 文档仍称 B02/B03/B06「未合入」、`OrchestrationRouter` 是「目标接口」 | **移植并重写**（与代码逐项核对，27 工具） |
| `dfc1551` mcp_runtime epoch | 每次调用铸造 epoch | D01 已有（b05 集成期） | 无需动作 |
| `50638ee` 工作流所有权 | 磁盘 QUEUED/RUNNING → UNCERTAIN | D01 已有 | 无需动作 |
| `50638ee` 启动事实 | STARTED/RUNNING 信封视为已启动 | D02 结算已覆盖 | 不移植 |
| `50638ee` A11/A12 期望值 | 27 工具面、C05 口径 | D01 已对齐 | 无需动作 |
| `a4ad3de` 命名空间导入 | `engine.plan_store` 可按包导入 | **缺失**：`from sqlite_init import …` 直接失败 | **移植** + 新增守卫测试 |
| `a4ad3de` B10 文档测试 | 文档测试随 27 工具面更新 | 部分（仍按 21 硬编码） | **移植**（改为读真实 `TOOL_DEFINITIONS`） |

### 为什么 A12 数字不同

| 套件 | 012 | 013 | 014 | 015 | 016 | 结果 |
|---|---|---|---|---|---|---|
| final-core `3c7171d` | PASS | SKIP | SKIP | PASS | PASS | 16 PASS / 2 SKIP |
| D01 `8312327` | PENDING | PENDING | PENDING | PENDING | PENDING | 13 PASS / 5 PENDING |
| **汇聚后** | **PASS** | PENDING | PENDING | **PASS** | **PASS** | **16 PASS / 2 PENDING** |

`013`（通用异步模型作业）与 `014`（双入口共用同一宿主矩阵的端到端证明）是**真未证明**，保持 PENDING 并写明差距；`012/015/016` 在 D01 里能力齐备，只是记账没跟上——汇聚把记账改成可执行断言，而不是改状态字。

---

## 5. 新布局集成期间发现的问题（已修）

| # | 问题 | 影响 | 修复 |
|---|---|---|---|
| 1 | `src/engine/plan_store.py` 与 `_orphan_recovery.py` 用裸 `import sqlite_init` / `import plan_store` | `import engine.plan_store` 直接 ImportError；A12-016 只能绕过真库 | 改为相对导入 + 顶层导入兜底；新增双风格导入回归 |
| 2 | 产品代码 8 处 `from src.n02 import …`，与 `n02.*` 并存 | 同一进程出现两份 `n02` 模块对象，`isinstance`/`patch` 会失配（实测 `src.n02.config is not n02.config`） | 统一为 `n02.*`（`src/` 是唯一导入根；`src.` 模式本身不可用，因为包内是绝对兄弟导入）；新增 AST 守卫 + 运行时单副本断言 |
| 3 | `docs/audit` 里的审计回归按旧布局找 `engine/`、`client_integration/`，且默认根 `parents[3]` 在新目录下解析成 `docs/` | B07/C04 回归在 D01 无法直接复跑 | 审计回归改为布局感知根定位（兼容 `engine/`、`src/engine/`、`adapters/client_integration/`） |
| 4 | B07 A10 审计在**模块导入期** `os.environ.pop` 数据根变量 | 与 B03 审计同进程运行时连带清掉对方环境，bridge 导入期拒绝 | 改为 `setUp` 取消 / `tearDown` 还原 |
| 5 | `_persist_workflow_state` 写失败只置 `UNCERTAIN` + 原因码，缺 `replay_allowed` | 消费方读不到键，可能把「缺键」当「可重放」 | 统一走 `_uncertain()`，补 `replay_allowed=False` / `reconcile_required=True` |
| 6 | 新 worktree 缺 `tools/browser/node_modules` | release hygiene 门 `VENDOR_MISSING`，打包类测试 NOT_RUN | 记录为先决条件并补齐（不入库） |
| 7 | `source_digest` 直接哈希原始字节，CRLF/LF 会让同一提交算出不同摘要 | `test_n01_runtime` 三项在干净检出上必失败（RC `8312327` 的摘要来自 LF 工作区，CRLF 检出必然报「源码已漂移」） | 文本文件按 CRLF→LF 归一化后再哈希，二进制（首块含 NUL）保持字节精确 |
| 8 | 摘要把 `docs/audit` 算进源码身份，但 `release_guard.DENY_PREFIXES` 不发布它 | 每加一份审计记录就改一次「源码摘要」，源码树与产物包身份永远对不上 | 摘要排除 `docs/audit` / `docs/internal` / `docs/archive`，与发布门对齐 |

另外三处只在报告里记录、不改：

- `src/n04_workflows/payloads.py` 里的 `from src.pricing/…` 全是**示例字符串**（生成脚手架内容），不是产品导入；AST 守卫按导入节点判定，不会误报。
- 终端编码差异：本机 stdout 默认 cp1252，跑测试需 `-X utf8` / `PYTHONIOENCODING=utf-8`。
- `src.agenthub_orchestration.*` 这种「以 src 为命名空间」的导入方式本身不可用（包内是绝对兄弟导入），因此不保留任何 `src.` 兜底分支。

---

## 6. 改动清单

产品代码：

- `src/engine/plan_store.py`：相对导入 + 兜底
- `src/engine/_orphan_recovery.py`：相对导入 + 兜底
- `src/agenthub_orchestration/jobs.py`、`local.py`：`n02.*` 规范化
- `src/agenthub_projects/cli.py`、`src/agenthub_task_center/lifecycle.py`、`src/app/l05/l05_core.py`、`src/personal/controller/jobs.py`：同上
- `src/agenthub_workers/agenthub_mcp.py`：写失败投影补反重放字段
- `src/agenthub_runtime/version.py`：源码摘要按行尾归一化；排除发布门已拒收的 `docs/audit`、`docs/internal`、`docs/archive`

测试与记账：

- `tests/a12/contracts.py`：012/015/016 转 AVAILABLE，更新 013/014/authority_snapshot/disconnect 的差距描述
- `tests/test_a12_cross_layer_acceptance.py`：012/015/016 真断言（派单拒绝零模型调用 / 执行器绑定失败 / 监督栅栏 + 工作流投影）
- `tests/test_r17_e01_core_convergence.py`（新，14 项）：命名空间导入、单副本 `n02`、零token 退款、已启动不退款、写失败反重放、磁盘 RUNNING 历史化、A12 记账一致性、摘要行尾不变性/二进制精确/审计文档不参与身份
- `tests/test_r17_b10_leader_orchestration_doc.py`：工具面改为读真实 `TOOL_DEFINITIONS`
- `docs/leader/skills/agenthub-orchestration/{SKILL.md,examples.md}`：双层入口、27 工具、仍属目标的接口
- `docs/audit/r17_b07/tests/*`、`docs/audit/r17_c04/{tests/*,crash_child.py}`：布局感知
- `VERSION.json`：`baseline_id=c2edd6d`、`build_id=v061-r17-e01-convergence`、摘要按当前树刷新

---

## 7. 验证证据

| 项 | 命令（要点） | 结果 |
|---|---|---|
| 全量 | `python -B -X utf8 -m unittest discover -s tests -t .` | 1191 项 / 1184 PASS / 7 SKIP / 0 FAIL（§7.1） |
| A12 | `python -m tests.a12.runner` | `{'PASS': 16, 'FAIL': 0, 'PENDING': 2}`，unittest 18 / skipped 2 |
| B07 审计 | `python -m unittest docs.audit.r17_b07.tests.test_b01_audit test_b03_audit test_a10_audit` | 11 项 OK |
| C04 审计 | `python -m unittest docs.audit.r17_c04.tests.test_c04_security` | 8 项 OK |
| 新增回归 | `python -m unittest tests.test_r17_e01_core_convergence` | 14 项 OK |
| 布局 | `git ls-tree --name-only HEAD` | 26 项，未增删 |

环境：CPython 3.12.10（`C:\Users\Song\AppData\Local\Programs\Python\Python312`），worktree 内 `.venv` 由 `wheels/` 离线安装 `requirements.lock`（cryptography / msgpack / pyflakes）；数据根 `D:\AgentHub\temp\e01\*`（仓库外）。

### 7.1 全量测试

| 树 | 结果 | 说明 |
|---|---|---|
| D01 RC `8312327` 干净检出（`dev/r17-e01-baseline`） | `Ran 1177 tests` / `FAILED (failures=3, skipped=10)`，657s | 3 项全为 `test_n01_runtime`（doctor digest / copy digest / switch drift）：检出是 CRLF，而 `VERSION.json` 记录 LF 摘要，属继承缺陷 |
| 汇聚 `r17/e01-convergence` | `Ran 1191 tests` / `OK (skipped=7)`，548s | 1184 PASS / 7 SKIP / 0 FAIL；日志 `D:\AgentHub\temp\e01\conv_final3.log` |

- 1177 → 1191：新增 `tests/test_r17_e01_core_convergence.py` 14 项。
- SKIP 10 → 7：A12 的 012/015/016 由 PENDING 转真断言（少 3 个 skip）；其余 7 个与基线同源（5 个依赖 `AGENTHUB_CODEX_EXE` 的离线跳过 + A12 的 013/014）。
- 基线那 3 项摘要失败在汇聚树转绿，依据是 §5 的行尾归一化与 `docs/audit` 排除；`VERSION.json`（`source_file_count=1634`、`source_digest=sha256:ae70f85c…`）与树内实时计算逐字节一致，且把 `README.md` 改回 CRLF 后摘要不变（`SourceDigestStability`）。

- 干净检出验证：对提交后的版本单独 `git worktree add --detach` 出一棵新树，其 `source_digest` 与 `VERSION.json` 记录的 `sha256:ae70f85c…` 完全一致（`source_file_count=1634`），证明“换一台机器、换一种行尾检出”不再报漂移。

> 未运行（按边界要求排除）：真实 Provider 调用、真实安装目录、真实预算扣减与账户授权变更、任何 push。

---

## 8. 交给并行团队

- **E02 国内 Agent 执行**：派单入口只有 `ah_dispatch_task` / `ah_parallel_dispatch` 与 Controller `agenthub_job_*`；新增 provider 必须走 `client_integration` 注册表与 `identity/adapter` 校验，不得绕过 `WorkerExecutor`。
- **E03 独立测试宿主**：D07 遗留 6 项 `RESOURCE_NOT_READY` 属资源侧；测试宿主应复用 `AGENTHUB_DATA_ROOT_MODE=test` + 仓外数据根，不要把 `docs/audit` 当包导入（用 `-m unittest docs.audit.…`）。
- **E04 可信授权与用量**：可信证据的唯一入口是 `agenthub_orchestration.evidence`（宿主签名），不要新增第二套 HMAC 方案；额度处置只认 L01 结算。
- **E05 异步执行**：`b03.async_submit` 仍是 PENDING；接线时保持「UNCERTAIN 不重放」与 `WORKFLOW_OWNER_UNVERIFIED` 历史化。
- **E06 国内模型接入**：模型名只写 catalog 真实 ID；`QUOTA_UNKNOWN` 对非 Local fail-closed。

---

## 9. 边界声明

未 push；未改 `r17-final-core` / `r17-d01-integration-rc` 的既有提交与 tag；未触碰真实安装目录、真实预算、账户授权；未调用任何真实 Provider；所有测试数据根在仓库外；根目录仍为 26 项。