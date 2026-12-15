# R17-D07 独立系统验收报告

- 验收人：独立验收（D07），不代表 B01/B02/B03/B06/B07/A12 任一实现团队
- 验收日期：2026-12-15
- 解释器：CPython 3.12.10（`C:\Users\Song\AppData\Local\Programs\Python\Python312\python.exe`）
- 数据根：全部使用 `AGENTHUB_DATA_ROOT_MODE=test` + `AGENTHUB_TEST_DATA_ROOT` 的临时根，位于仓库之外
- 未 push；未调用真实模型；未修改业务实现

## 0. 结论

**不通过（NOT PASS，有条件）。** 安全内核的大部分硬约束在冻结候选上成立，但当前候选不满足“可发行”的三项前置：候选未冻结、发行卫生门禁失败、存在 1 个中危可用性缺陷。

| 维度 | 结论 | 依据 |
|---|---|---|
| MCP 协议与本地优先 | 通过 | 9 个 `ah_*` 工具、协议错误码、0 token 本地检查、路径/命令防护 |
| 资源发现与绑定 | 通过 | A02 `resolve_binding` 精确匹配、缺失/歧义/碳路由拒绝 |
| 轻量派发（合成 Worker） | **无法在 dfc1551 建立** | MCP 入口已强制走真实资源绑定，合成 provider 被 `RESOURCE_NOT_READY` 拒绝；真实 provider 调用未获授权 |
| 治理/隔离/一次性授权/UNKNOWN | 通过 | B07 F1–F10 全部复核为已修复；A12 15/18 PASS，3 项 PENDING |
| 发行包安装与运行时 | 通过（材料齐备后） | `50638ee` + 已安装 vendor 依赖可构建；安装、Doctor、CLI、MCP、Skill 均可用 |
| 候选冻结 | **失败** | 验收期间 HEAD 两次漂移 `723eb9e → dfc1551 → 50638ee`，无冻结 SHA |

发行阻断项见第 5 节；缺陷与最小复现见 `FAILURES.md`。

## 1. 验收目标与 Git 实况

计划目标：`D:\AgentHub\dev\r17-final-core`，分支 `r17/final-core`。

验收开始（17:20 左右）实际状态：HEAD `723eb9e`，工作树干净。此时联合候选**并未完成**：A12、B02、B03-R2、B07、C01、C02、C04、C05、D03、D05 均不是 `723eb9e` 的祖先，D03 工作树还有未解决的合并冲突（`UU`）。

验收过程中（17:31–17:34）开发线继续推进，同一仓库出现 17 个新提交并重写 HEAD：

```
dfc1551 docs(r17-final): reflect integrated two-layer MCP in Leader skill; enable proven A12 contracts
ccebd62 fix(r17-final): close F3/F8 and bind REAL_VERIFIED claims to signed attestations
f5a1464 merge(r17/final-core): integrate B07 (9d148d9)
df13b13 merge(r17/final-core): integrate A12 (34cc1e3)
14914b1 merge(r17/final-core): integrate B10 (176ccb7)
5d9c89b merge(r17/final-core): integrate B08 (a157d5a)
a7a24cc merge(r17/final-core): integrate C05 quota numeric edge hardening (981120c)
36b6256 merge(r17/final-core): integrate A10-R5 (fed86ca)
84b52cb merge(r17/final-core): integrate C04 (e77e86e)
7af25ea merge(r17/final-core): integrate B03-R2 (018d053)
7eacd12 merge(r17/final-core): integrate B02 (a2398cc)
25c7b7d merge(r17/final-core): integrate C02 (c060f47)
17e3065 merge(r17/final-core): integrate C01 (5bb5217)
…（另含被合并分支自身的 4 个提交）
```

同时工作树有 2 个未提交修改（去除文档中的机器路径）：

```
 M R17-A10-R5.md
 M docs/R17_B08_DOUBAO_WORKER_READINESS.md
```

处置：不修改候选，改为在**冻结快照**上判定。

- `D:\AgentHub\dev\r17-d07-final`：`git worktree add --detach dfc1551`，只额外放入测试侧 `audit/r17_d07`（未提交进产品）
- `D:\AgentHub\dev\r17-d07-latest`：`git worktree add --detach 50638ee`，用于漂移后的最终复跑
- `D:\AgentHub\dev\r17-d07-acceptance`：分支 `r17/d07-acceptance`，基于 `723eb9e`，承载验收框架本身
- 证据：`723eb9e`、`dfc1551`、`50638ee` 三套。**矩阵以 `dfc1551` 为准，`50638ee` 复跑结果一致**。

### 1.1 漂移后的最终状态（50638ee）

验收结束时 HEAD 再次前移到 `50638ee fix(r17-final): align workflow ownership, launch facts and release hygiene`，工作树干净。相对 `dfc1551` 的差异：

```
R17-A10-R5.md                            | 2 +-
agenthub_orchestration/dispatch.py       | 3 +++
agenthub_workers/agenthub_mcp.py         | 14 ++++++--------
docs/R17_B08_DOUBAO_WORKER_READINESS.md  | 6 +++---
l01/bridge.py                            | 3 +++
tests/test_a12_cross_layer_acceptance.py | 2 +-
tests/test_ae05_n03_mcp_clients.py       | 6 +++++-
tests/test_r17_b05_core_integration.py   | 15 ++++++++++++++-
```

- 文档机器路径已修正 → 发行卫生门禁的 `MACHINE_PATH` 消除
- 在该工作树安装 `tools/browser` 依赖后，发行构建通过：1740 文件，SHA256 `93aa5c16…428c0e52`
- D07 验收集在 `50638ee` 复跑结果与 `dfc1551` 完全一致（12 PASS / 1 FAIL / 6 BLOCKED），差异提交未改变本轮结论

结论仍受“候选持续移动”制约：本轮**没有**一个被冻结、可签发的 SHA。

## 2. 方法与证据等级

所有 MCP 用例都通过**真实子进程 + 真实 stdio JSON-RPC**执行：

```
python -B -X utf8 -m agenthub_workers.agenthub_mcp
```

- 独立进程、逐行 JSON-RPC、`initialize → tools/list → tools/call`，原始收发逐行写入 `transcripts/*.log`
- 临时数据根 + 临时项目 + 合成 Worker（CPython 运行的桩，模拟 Antigravity 事件协议）
- Host Trust 使用产品自身的 `provision_local_owner_trust` 在临时根内用 DPAPI 密封密钥；trust root、quota ledger 均走产品 API
- 证据等级：
  - **REAL_LOCAL**：真实进程/真实文件系统/真实 git，无模型调用（协议、Doctor、本地检查、安装）
  - **SYNTHETIC**：真实代码路径，但 Worker/provider 为合成或测试替身
  - **BLOCKED**：契约要求真实 provider/人工 TTY，未获授权或不满足条件，本轮不建立结论
  - **NOT_RUN**：未执行

合成 Worker 明确不是完整真实 Agent：它只验证协议、账务、身份、证据链、隔离与失败语义，**不能替代真实模型的端到端验收**。

## 3. 执行结果（dfc1551）

### 3.1 MCP / 本地优先 / 派发（19 例）

| 编号 | 用例 | 原始状态 | 裁定 | 等级 |
|---|---|---|---|---|
| P01 | 握手、9 工具、ping | PASS | 通过 | REAL_LOCAL |
| P02 | 非法 JSON(-32700)、未知方法(-32601)、未知工具 | PASS | 通过 | REAL_LOCAL |
| P03 | 未声明数据根 | PASS | 通过：`host_trust.code=DATA_ROOT_UNSET`，不猜测、不落盘 | REAL_LOCAL |
| P04 | 本地检查 0 token；curl/`python -c`/路径逃逸被拒 | PASS | 通过 | REAL_LOCAL |
| R01 | `ah_status` 主机/信任/预算/租约发现 | PASS | 通过，`model_requests=0` | REAL_LOCAL |
| R02 | 产品形状 policy（无 `default_project`）下的 `ah_status` | FAIL | **缺陷 D07-F01** | REAL_LOCAL |
| R03 | 本地优先不启动 Worker | PASS | 通过 | REAL_LOCAL |
| R04 | fastpath：format→local/0，fix→1，run_only test→local | PASS | 通过 | REAL_LOCAL |
| R05 | A02 绑定：精确/缺失/歧义/碳路由 | PASS | 通过 | SYNTHETIC |
| D01 | MCP→信任根→L01→Worker→产物 | BLOCKED | **BLOCKED**：`RESOURCE_NOT_READY` | SYNTHETIC |
| D02 | 有回执无产物 | PASS | 通过（`REJECTED/ARTIFACT_MISSING`）；附带 D07-F02 | SYNTHETIC |
| D03 | Worker 上报模型不符 | BLOCKED | BLOCKED（未到 Worker；资源绑定先拒） | SYNTHETIC |
| D04 | 超时终止 | BLOCKED | BLOCKED（同上，未到 Worker） | SYNTHETIC |
| D05 | 有产物无回执 | PASS | 通过（`REJECTED/INVALID_JSON`） | SYNTHETIC |
| D06 | 碳路由/越权项目/全局禁用客户端 | PASS | 通过（全部 BLOCKED，0 次启动） | SYNTHETIC |
| X01 | 跨进程授权与额度连续性 | BLOCKED | BLOCKED（派发前被资源绑定拒绝） | SYNTHETIC |
| B01 | 并行预算竞争（1 额度 / 2 任务） | BLOCKED | BLOCKED：`RESOURCE_NOT_READY` 先于预算判定 | SYNTHETIC |
| B02 | 并行隔离工作树 + 集成 + 回归 | BLOCKED | BLOCKED（同上） | SYNTHETIC |
| G01 | UNCERTAIN 禁止重放 | PASS | 通过：`can_replay=False`、`UNCERTAIN_REPLAY_FORBIDDEN` | SYNTHETIC |

`dfc1551` 上 `RESOURCE_NOT_READY` 的根因已定位：`agenthub_orchestration/mcp_runtime.py:62` 用 `host_bindings()`（真实 registry/capability matrix）调用 `resolve_binding`，合成 pin 不再被接受。**这是收紧后的 fail-closed 行为，不是回归**；但意味着没有真实 provider 授权就无法通过 MCP 端点验证 Worker 端到端。

对照 `723eb9e`：同样的合成路径可以走到 `RESULT_READY`（产物 SHA-256、模型匹配、日额度扣减、单次启动均正确）。即“轻量派发机制”本身在 `723eb9e` 已被真实进程验证，`dfc1551` 增加的是上游资源门禁。

### 3.2 B07 F1–F10 复核（REAL_LOCAL + SYNTHETIC）

在 `dfc1551` 上运行 B07 原始回归测试与复现脚本（`R17_B07_*_REPO` 指向冻结快照）：

| 项 | 内容 | 结论 | 证据 |
|---|---|---|---|
| F1 | 隔离计划后 PENDING 步仍可执行 | **已修复** | `repro_b03_quarantine_pending.txt`：`b=BLOCKED`、`RECOVERY_REQUIRED`、执行步数 0；`test_b03_audit` OK |
| F2 | 一次性吊销失败仍宣称已吊销 | **已修复** | `test_a10_audit` 6/6 OK |
| F3 | 显式启动拒绝仍留 RESERVED | **已修复** | `repro_b03_start_blocked_stuck.txt`：`BLOCKED`、`launch_started=False`、`RELEASED`、`reserved=0` |
| F4 | 零 token 口径与退款不一致 | **已修复** | `repro_b01_b03_refund_divergence.txt`：`daily_refund_calls=1`，与 `launch_started=True` 自洽；B03 回归 OK |
| F5 | Canary B 前置记录可伪造 | **已修复** | `test_a10_audit` OK |
| F6 | `max_turns=1` 被当作请求/费用上限 | **已修复（记录口径）** | `test_a10_audit` OK；仍未调用真实模型 |
| F7 | 一次性授权在崩溃/重复 provision 下不持久 | **已修复** | `test_a10_audit` OK |
| F8 | LIGHTWEIGHT owner 双 `None` epoch 绕过 | **已修复** | `repro_b01_epoch_none.txt`：`BLOCKED/APPROVAL_EPOCH_REQUIRED`，派发 0 次 |
| F9 | `task_id` 清洗碰撞 | **已修复** | `repro_l01_history_collision.txt`：两者 history 路径不同、`task_id_match=True` |
| F10 | Broker 数据根隐式回退 | **已修复（静态）** | `broker_port.py:124-141` 显式绑定，缺失即 `BROKER_DATA_ROOT_UNBOUND` |

B07 回归测试合计：B01 2/2、B03 3/3、A10 6/6 全部通过。

### 3.3 A12 跨层验收（SYNTHETIC）

`dfc1551` 自带 A12 套件：**15 PASS / 0 FAIL / 3 PENDING**（18 例，测试侧两处补丁后）。
`50638ee` 原样运行：**14 PASS / 1 ERROR / 3 PENDING**；唯一 ERROR 仍是 A12-012 的 `DATA_ROOT_INSIDE_APP`（D07-F03 未修），B07 回归在 `50638ee` 上仍 3/3 模块全绿。

- PENDING：A12-013（通用异步模型任务 API 未暴露）、A12-014（Worker MCP 已接 `OrchestrationRouter`，Controller 侧仍只做本地确定性任务，主机矩阵端到端对等未证明）、A12-016（`plan_store` 导入失败，supervisor 投影未被执行）
- 注意：套件默认把沙箱数据根放在应用目录内，`dfc1551` 的数据根守卫会拒绝（`DATA_ROOT_INSIDE_APP`），因此需要测试侧两处小改（`A12_EVIDENCE_ROOT` 支持外部根、`relative_to` 容错）。这本身是 **D07-F03**。
- A12-005B（结果侧伪造 `REAL_VERIFIED`）在 `dfc1551` 已通过：`ccebd62` 把断言绑定到签名 attestation。

### 3.4 发行包安装与运行时（REAL_LOCAL）

| 检查 | 结论 | 证据 |
|---|---|---|
| 冻结源码构建 | **REFUSE**：`MACHINE_PATH (R17-A10-R5.md, docs/R17_B08_DOUBAO_WORKER_READINESS.md)` + `VENDOR_MISSING(tools/browser/node_modules)` | `release/build-refusal-pristine.txt` |
| 去掉 2 个违规文档后构建 | 通过：1738 文件，SHA256 `a6cb2bd3…b1118d` | `release/`（构建输出） |
| 安装（install.cmd，离线 wheels） | 通过：venv 3.12.10、cryptography 50.0.2 | `release/install-output.txt` |
| Doctor（未配置数据根） | install 报 WARN，`doctor --explain` 报 FAIL（`DATA_ROOT_UNSET`） | `doctor-installed.txt` |
| Doctor（显式 `AGENTHUB_DATA_DIR`） | **PASS** | 同上 |
| Worker MCP（`agenthub-mcp.cmd`） | 握手 OK，9 工具，`0.6.0-cost-router` | `release/worker-mcp.json` |
| Controller MCP（`mcp_ping.cmd`） | 27 工具，`agenthub_list_projects` OK | `release/controller-mcp-ping.txt` |
| CLI（`agenthub.cmd --help` / `status`） | 通过 | `release/cli-status.txt` |
| Leader Skill | `leader/skills/agenthub-orchestration/SKILL.md`，`current = r17/final-core`，白名单与 9 个 `ah_*` 实际工具一致 | 源码检查 |

`wizard.cmd --data-root <path>` 在无 TTY 下阻塞（等待交互确认），因此无头安装无法自动到达“Doctor PASS”；这是 **D07-F06**。

## 4. 证据等级与不可主张项

- 本轮**没有**真实模型调用：D01–D06、X01、B01–B02 的 Worker 均为合成桩；`dfc1551` 上这些路径被资源绑定拒绝。
- 因此不能主张“完整真实 Agent 验收通过”；只能主张“MCP/账务/身份/证据/隔离/失败语义在合成 Worker 上成立，且真实 provider 的准入被收紧为 fail-closed”。
- 人工审批（N02 `task-approve`）在非 TTY 下按设计拒绝（`REFUSED: task-approve requires a real console`），完整“审批→执行→导出”链路本轮 **BLOCKED**，未伪造 TTY。
- 未验证项：真实 provider 的模型匹配/请求数/费用；N02 人工审批后全链路；Controller MCP 21+ 工具的行为语义（仅验证握手与项目列举）。

## 5. 发行阻断

1. **候选未冻结**：HEAD 在验收期间两次漂移 `723eb9e → dfc1551 → 50638ee`。冻结前无法签发任何发行结论；需要 tag/RC 引用并冻结验收窗口。
2. **发行卫生（已在 50638ee 修复）**：`dfc1551` 因 `R17-A10-R5.md`、`docs/R17_B08_DOUBAO_WORKER_READINESS.md` 的机器路径被拒；`50638ee` 已修正。构建前置仍需安装 `tools/browser` 依赖（`VENDOR_MISSING`），CI 需显式执行 `npm ci --prefix tools/browser`。
3. **D07-F01（中危）**：`ah_status` 对“产品自己写出的”项目策略抛 `ConfigError: unknown project: agenthub`，是外部 Agent 的第一个只读调用。
4. **A12 套件不可在合规数据根下直接运行**（D07-F03）：测试沙箱默认在应用目录内，被产品守卫拒绝。
5. **端到端真实 Agent 验收缺口**：无授权的真实模型调用不执行；合成 provider 已被资源绑定拒绝。要完成真实验收，需要 owner 明确授权一次有界真实调用。

## 6. 交付物

- 验收框架：`audit/r17_d07/`（`runner.py`、`cases.py`、`harness/`、`tools/`）
- 矩阵：`audit/r17_d07/ACCEPTANCE_MATRIX.md`
- 失败清单：`audit/r17_d07/FAILURES.md`
- 原始证据（不在仓库内）：
  - `D:\AgentHub\evidence\r17-d07-dfc1551\` —— 冻结快照 `dfc1551`（权威）
  - `D:\AgentHub\evidence\r17-d07-final-20261215\` —— `723eb9e` 对照
  - `D:\AgentHub\evidence\r17-d07-acceptance-20261215\` —— 首轮与安装证据
  - 每个用例含 `evidence/<ID>.json`、`transcripts/<ID>-*.log`、`RESULTS.json`、`SHA256SUMS.txt`