# AgentHub Dispatcher v0.3.2 · AH-NEXT-14

**开始使用：[QUICKSTART.md](QUICKSTART.md)。** Windows 使用 `AgentHub.ps1`，跨平台使用 `python agenthub.py`；`--project` 选择独立项目。支持 init / doctor / plan / dry-run / run / status / review / reconcile / export。

v0.3.2 沿用现有 PlanRunner、Leader authority 和三类各司其职的数据库。真实 CLI 在唯一 process authorizer 消费单次授权，绑定实际 client/model、完整 tuple、prompt/plan hash；旧 pipeline 委托同一 runner。默认项目为零模型预算的合成 Python 工程，不自动开放真实项目。

本轮已取得：豆包历史 9 用例复用 → 独立 Codex 审查拒绝 → 一次真实豆包 TC-002 字段整改 → L0 与独立复验 → Leader 接受。OpenCode 本轮一次免费模型调用返回额度耗尽，未审查成功；WorkBuddy 是 MANUAL_REQUIRED 文件交接；OS 隔离未验证。实际结果及限制见 `docs/AH_NEXT_14_INTEGRATION.md`。

以下保留既有实现说明，历史版本号与历史测试记录不代表本轮实测。

默认配置关闭真实启动。`adapters.unified.UnifiedAdapter` 为 AgentAdapter 与 ClientAdapter 提供统一操作和结果 envelope；Leader 与 PlanRunner 的业务台账仍独立，由 Leader 侧 append-only 关联事件记录显式映射和对账。设计边界见 `docs/AH_NEXT_12_ARCHITECTURE.md` 。

| 能力 | 候选版范围 |
| --- | --- |
| 计划执行 | 有效租约与当前 attempt fencing、显式启动意图、启动与预算分离、人工对账 |
| Leader | 登记、依赖门控、每客户端单并发、启动限额、证据回收、审核、状态汇总 |
| 豆包 CLI | 固定 `seed-lite-7b / low`、`ask_always`、无交互标准输入、结构化 JSON 回收 |
| OpenCode CLI | 固定免费模型、独立 XDG 配置、拒绝工具、JSON 终结事件、明确额度错误 |
| 桌面客户端 | 支持能力探测及人工状态。WorkBuddy 官方本地助理 API 需要独立应用授权。 |
| 隔离 | 分离工作和证据路径。两者仍使用同一 Windows 身份，OS 隔离未验证。 |

### v0.3.0 state authority

- Leader owns cross-client task state and review; PlanRunner/PlanStore owns plan DAG step state and leases; `ledger.sqlite3` records per-run launch and budget history. No databases are merged.
- `Leader.link_plan_step()` binds `leader_task_id`, `plan_id`, `step_id`, `run_id`, `attempt_id`, `client_id`, and optional `session_id` once per attempt. `reconcile_plan_step()` appends an actor/reason/evidence event and never overwrites either authority's status.
- `link-plan-step`, `reconcile-plan-step`, and `plan-links` expose the association record. Reconciliation reads the registered PlanStore and ledger paths and recomputes evidence hashes for files under the registered plan-run evidence root. Supply evidence URIs relative to that root; caller snapshots and absolute evidence paths are not authoritative.
- Leader and PlanRunner share `leader.sqlite3`. Set `AGENTHUB_LEADER_DB` to the same absolute path when their state roots differ, or inject the same database path into both constructors. Conflicting explicit and environment paths fail closed. PlanRunner registers each plan's canonical PlanStore, ledger, and evidence root before execution.
- Real CLI launches require a full plan/step/attempt/run tuple and a single-use Leader authority receipt at the process boundary. Standalone Leader CLI launches without that receipt are blocked before process creation.
- The real adapters also require their expected Leader authority database to be bound during trusted Leader or PlanRunner initialization. A `DispatchAuthority` object supplied only through a task is rejected when it does not use that pre-bound path; direct adapter instances with no bound authority fail closed.
- `ProcessSupervisor` run directories are single-use and attempt-bound. Invalid timeouts are rejected before process launch. `UNCERTAIN` remains manual-only.
- The WorkBuddy Open API candidate and its 8-test mock-server suite are currently separate in the handoff's `workstreams/workbuddy` branch. Real OAuth/API and NTFS ACL denial are not verified.

```powershell
python -B -X utf8 leader.py --state <dev-root>/lab/my_candidate capabilities
python -B -X utf8 leader.py --state <dev-root>/lab/my_candidate enqueue synthetic-task.json
python -B -X utf8 leader.py --state <dev-root>/lab/my_candidate summary
python -B -X utf8 tests/run_all.py
```

任务只接受 `task_id`、`client`、`synthetic: true`、`prompt` 和 `depends_on`。调用方核实输入只含合成数据。真实调用额外需要操作员在独立运行目录签发本机配置，经 `--profiles` 加载。格式见 `configs/clients.example.json`，包括固定可执行文件路径、SHA-256、版本、预检结论和启动上限。发布例子不包含真实授权。每个工作项只分配一次 run_id。

`launch` 和 `resume` 等待专用进程。可从另一终端使用 `poll` 和 `cancel`。取消仅作用于监督器持有的子进程。 `get-result` 验证结果文件，`review` 人工接受或拒绝，`reconcile` 核对证据与预算。监督器异常退出时，操作员确认监督器及子进程均已退出后，可用 `reconcile TASK --processes-stopped --note "证据说明"` 结清运行状态为 `UNCERTAIN`，保留预算记录。未知结果禁止自动重放。

`pipeline` 演练三条合成需求的 L0 提取、豆包用例生成、OpenCode 审核和 L0 汇总。启用真实配置才会启动客户端。CLI 结果、MCP 连接和 MCP 业务提交各自取证。 `REAL_CLI` 是固定本机客户端的进程来源。JSON 终结、模型供应方遥测及业务验收另有判据。供应方未返回用量时，启动预算只计一次已观察到的 CLI 启动。进程与 SQLite 间的更新存在不确定窗口。

计划预约另由 `dispatcher.py plan reconcile-budget` 按 attempt ID、run ID 和人工证据结清。该命令只对账，不会重启任务。

真实验收证据与本机运行库留在本轮工作目录。交付状态见 `AH_NEXT_11_REPORT.md`。

## v0.2.8 保留功能

这是一个**隔离的本地 POC**，不是生产调度系统。v0.2.8 基于冻结的 v0.2.7，在保留有界并行 DAG 调度（默认并发 1，最大 4）的基础上，新增租约 fencing token、真实进程启动证据、MOCK/REAL 来源分离、PLAN.md 身份与修订事务、路径 TOCTOU/符号链接防护。不接入真实 MCP 派发、不调用高成本模型。

> 默认行为是只读/干跑。真实 CLI 启动需要本机专用配置、显式授权和预算，且不会随源码包分发。本轮 v0.2.8 开发与测试均未启动真实豆包 CLI。

---

## 1. v0.2.8 实际能力

| 能力 | 状态 |
|---|---|
| `PLAN.md` + `PLAN.json` 读取、哈希关联、DAG 校验 | 已实现；v0.2.8 身份只从初始元数据块读取 |
| `plan validate / dry-run / execute / status / export` | 已实现 |
| `plan retry / revalidate / accept / recover` | 已实现，均为显式操作 |
| L0 确定性步骤（零模型启动） | 已实现，可并行 |
| L1 CLI_ARTIFACT_WORKER 步骤 | 已实现；并行调度接口存在，真实 CLI 并发默认关闭 |
| 有界并行 DAG 调度（ready queue、默认 1、最大 4） | v0.2.7 实现 |
| 计划级 + 步骤级持久化启动预算（原子预留） | 已实现 |
| 步骤状态 CAS 启动（禁止重复启动） | v0.2.7 实现 |
| 单写者计划租约（两个调度器不能同时执行同一计划） | v0.2.7 实现 |
| 租约 epoch fencing、exact attempt 绑定、旧 Worker 写入拒绝 | v0.2.8 新增 |
| UNCERTAIN 恢复递增 epoch，旧 Worker 不可覆盖恢复结果 | v0.2.8 新增 |
| Popen 成功后先持久化 PID/启动时间/run_id，再进入监控 | v0.2.8 新增 |
| 已启动但结果不确定 -> UNCERTAIN，保留预算、禁止自动重放 | v0.2.8 修正 |
| MOCK_PASS 与 REAL_PASS 来源分离；fake 永不产生 REAL_CLI_ARTIFACT_PASS | v0.2.8 修正 |
| 真实 CLI 结果绑定可信启动证据、CLI verdict 与当前 run_id | v0.2.8 修正 |
| 修订语义漂移拒绝、修订事务 + version/hash CAS | v0.2.8 新增 |
| 输入/工作目录 symlink、realpath 逃逸、open 后 TOCTOU 校验 | v0.2.8 新增 |
| 依赖阻断、UNCERTAIN 阻断下游、已完成步骤跳过 | 已实现 |
| 进程异常退出后不自动重放、显式 `plan recover` | 已实现 |
| 人工验收证据绑定 | 已实现，**不提供身份认证** |
| CLI 工具限制/文件系统隔离 | **未实现**：`TOOL_RESTRICTION_NOT_ENFORCED` / `ABSENT` |
| L2/L3、真实 MCP 派发 | 未实现/未执行 |

---

## 2. 快速开始

```powershell
$env:PYTHONHOME=$null
cd <解压目录>

python -B -X utf8 dispatcher.py plan validate --plan plans\P-DEMO-01\PLAN.json
python -B -X utf8 dispatcher.py plan dry-run  --plan plans\P-DEMO-01\PLAN.json
python -B -X utf8 dispatcher.py plan status   --plan plans\P-DEMO-01\PLAN.json
python -B -X utf8 dispatcher.py plan export   --plan plans\P-DEMO-01\PLAN.json
```

`plan execute` 默认仍是干跑；加 `--execute` 才允许写计划状态和消耗已授权预算：

```powershell
python -B -X utf8 dispatcher.py plan execute --plan plans\P-DEMO-01\PLAN.json --execute --max-concurrency 2
```

并发参数：

- `--max-concurrency 1..4`，默认 `1`（等价于 v0.2.6 串行行为）；
- `--allow-l1-parallel`：打开 L1 并行调度接口；只有在 adapter 声明 `l1_parallel_capable` 时才允许，真实 `DoubaoAdapter` 固定为 `False`；
- `--lease-seconds`：单写者计划租约，默认 900 秒；运行中由调度器心跳续租，进程死亡后租约到期才可被接管。

命令退出码：`COMPLETED*` 为 0，`PARTIAL_UNCERTAIN` 为 7，其余（含 `PLAN_LOCKED` / `RECOVERY_REQUIRED` / `PLAN_LEASE_LOST`）为 6。

---

## 3. 计划结构

计划由两个文件组成：

- `PLAN.md`：人可读的目标、步骤说明、静态验收要求。**不记录动态预算消耗**。
- `PLAN.json`：程序解析的权威结构；通过 `plan_md_sha256` 绑定 Markdown 原始文件，并将规范化后的正文指纹写入持久化语义契约。

每个步骤声明：

```text
step_id / task_id / execution_mode / route_level / task_type / handler
input_files / objective / output_schema / acceptance_checks
dependencies / model_profile / budget / escalation_conditions
```

任务类型包括：

- `requirement_analysis`
- `test_case_design`
- `document_review`
- `log_analysis`
- `code_review`
- `test_case_validation`
- `temperature_summary`

`task_id` 必须是 `{plan_id}.{step_id}`。L0 步骤只能使用本地 handler，启动预算必须为 0；L1 步骤才可进入 CLI 路径。

---

## 4. 计划修订安全（v0.2.5 + v0.2.6）

v0.2.5 在 `plan_state.sqlite3` 中持久化计划级和步骤级**语义契约**（canonical JSON）。v0.2.6 进一步将 `PLAN.md` 语义指纹纳入计划级契约。一次版本/哈希修订只允许：

- 更新 `plan_version`、`PLAN.json` 哈希、`PLAN.md` 哈希；
- 调整每步 `budget.max_launches`，但不能低于已用 + 已预留。

PLAN.md 语义指纹会覆盖目标、步骤、验收要求和安全边界正文；只规范化初始 key/value 元数据块中的 `plan_version` 行，并忽略 `## 版本修订` 下格式正确的版本号列表项。该区块中的普通说明、非版本列表项和代码块仍参与指纹，不能借 changelog 隐藏语义变化。正文中重复声明的预算数字仍属于契约，不能随预算修订悄悄改变。以下任何一项变化都会使修订被拒绝，并要求使用新的 `plan_id`：

```text
objective
input_files（含每个文件的 SHA-256）
dependencies
output_schema
acceptance_checks
model_profile
handler / task_type / execution_mode / route_level
budget.timeout_seconds
acceptance_authority
data_class
计划总启动预算 total_launches
```

没有持久化语义契约的 v0.2.4 历史状态也不能被“猜着修订”；会明确要求新建 `plan_id`。历史状态和运行证据只归档，不会被覆盖，也不会被新语义继承。

`UNCERTAIN` 仍然禁止自动重放；只有显式的人工 `plan retry` 才能处理 `FAILED/BLOCKED`，且不会重置历史消耗。

---


## 5. 路由等级一致性（v0.2.6 AH-NEXT-09）

- `validate_plan()` 对每个步骤执行 `task_type.route_levels` 全等级检查，不再只检查 L0。
- 当前 PlanRunner 仅允许 L0 本地 handler 与 L1 豆包 CLI；L2/L3 即使被任务类型注册表声明，也会被当前执行器明确拒绝，直到对应适配器真实接入。
- `_profile()` 要求模型 Profile 的 `route_level` 与步骤一致，且当前必须为 L1；Profile 必须声明非空 `model_id`。
- CLI gate 返回的实际 `model_id` 必须与 Profile `model_id` 相同，否则在 Ledger 预留和进程启动前 BLOCKED。
- Ledger reservation 与步骤 verification evidence 的 `route_level` 均取自已验证的步骤声明，不再硬编码为 L1。

## 6. PLAN.md 语义指纹（v0.2.6 AH-NEXT-09）

计划契约新增 `plan_md_semantic_sha256`。计算前统一换行，仅规范化初始 key/value 元数据块中的 `plan_version` 行，并只忽略 `## 版本修订` 下格式正确的版本号列表项；该区块中的任意其他内容和代码块仍参与指纹。其余正文逐字参与指纹。因此目标、步骤、验收规则和安全边界变化不能沿用原完成状态。

- v0.2.5 已注册状态：只有当前 PLAN.json 和 PLAN.md 原始哈希完全匹配时，才可安全回填新语义指纹。
- v0.2.5 旧状态若要修订版本/文件哈希，但历史 Markdown 正文无法证明，则拒绝沿用完成状态，要求新 `plan_id`。
- 预算 cap 修订仍可通过，但 Markdown 中重复写出的具体预算数字属于契约内容；建议计划文档引用 PLAN.json 的预算字段，不重复写可变数值。

## 7. `test_case_design` 客观验收（v0.2.5 P1-02）

计划和提示词、程序检查三者一致，强制：

- 6–10 条用例（schema 的 `min_items=6`、`max_items=10`，检查 `case_count_range`）；
- `TC-001` 起连续且唯一（`case_ids_sequential`）；
- normal / boundary / invalid 各至少 2 条（`categories_present`）；
- 每条用例至少 2 个**非空有效步骤**（`case_steps_nonempty`）；
- 每条需求至少覆盖一次（`requirements_traceable`）；
- 不得引用未知需求（检查结果中的 `no_unknown_requirements`）；
- `ambiguities` 必须与输入中标注的 `[AMBIGUITY]` 集合精确相等：不缺失、不多出、不重复、不虚构（`ambiguities_declared`）。

对于 L1 的 `test_case_design`，`validate_plan` 要求计划声明**全部**上述必需检查；不能只写在提示词里而程序不检查。L0 的 `requirement_analysis` 仅要求不声明未知检查，因为其检查由本地 handler 完成。

---

## 8. 成本路由与预算

- L0：本地确定性 handler，零模型启动；
- L1：豆包 CLI `seed-lite-7b` / `effort=low`；
- L2：未启用；
- L3：需要人工升级，本轮未调用。

持久化预算记录：

```text
计划总启动预算 total_launches
步骤启动预算 launches_cap
已预留 launches_reserved
已消耗 launches_used
模型名称 / effort
真实 usage 或 UNKNOWN
```

预算预留在启动前完成，`reserve_launch` 原子检查计划总预算和步骤 cap。没有隐式重试，没有自动切换到更贵模型。

---

## 9. CLI 工具权限边界（v0.2.5 P1-03）

必须区分三个层次：

1. **提示词要求**：prompt 要求模型不使用工具。这只是文本约束，`PROMPT_ONLY_NOT_ENFORCED`。
2. **CLI 工具权限**：官方 CLI 2.38.2 没有可靠的逐工具禁用开关；`--permission-mode ask_risky` 是审批策略，不是工具白名单。当前标记 `TOOL_RESTRICTION_NOT_ENFORCED`。
3. **操作系统文件系统隔离**：没有沙箱，标记 `ABSENT`。

`ProcessSupervisor.allowed_tools` 只是进程退出后对已报告工具调用的**输出解析过滤**，不是 CLI 参数、不是操作系统白名单、不是执行时阻断。不能把它误称为工具级隔离。

数据边界仍然只允许：

```text
FICTIONAL_TEXT
SYNTHETIC_TEXT
```

真实项目敏感文件不得进入模型工作目录。当前没有可声明的盲测隔离；官方 CLI 在共享主机文件系统上运行时，程序无法证明模型没有读取其他路径。

未来可行的加固方向（本轮未实施、未修改系统配置）：Windows 独立低权限用户、NTFS ACL、独立虚拟机/容器、独立的无网络执行环境。采用这些方案前需要单独评审和用户授权。

---

## 10. 人工验收权限（v0.2.5 P1-04）

`accept_step` 不再仅凭 `--by` 字符串把步骤升级为 `ACCEPTED`。必须提供绑定证据：

```json
{
  "schema": "ah-plan-review-evidence/1",
  "plan_id": "P-...",
  "plan_sha256": "<64 hex>",
  "step_id": "STEP-02",
  "artifact_sha256": "<64 hex>",
  "reviewer": {
    "id": "reviewer-id",
    "display_name": "Reviewer Name",
    "kind": "human",
    "relationship": "INDEPENDENT_REVIEWER"
  },
  "review": {
    "conclusion": "ACCEPTED",
    "notes": "审查结论与依据",
    "reviewed_at": "2026-11-26T12:00:00+08:00"
  }
}
```

程序会校验：

- 证据 schema、`plan_id`、`plan_sha256`、`step_id`、`artifact_sha256` 全部匹配；
- `reviewer.id` 与 `--by` 一致，`reviewer.display_name`/`kind` 非空；
- `review.conclusion == ACCEPTED`，`notes`、`reviewed_at` 非空；
- 证据被复制到计划目录的 `reviews/` 并记录 SHA-256，不覆盖已存在证据。

但必须明确：`--by` 是**调用者自报字符串**，`acceptance_authority` 只是 PLAN.json 中的本地策略列表，**不是身份认证**。结果固定记录：

```text
reviewer_authentication = NOT_VERIFIED_SELF_DECLARED_STRING_MATCH
authority_basis = LOCAL_PLAN_STRING_MATCH_NOT_AUTHENTICATION
```

没有真实审查证据时，步骤保持 `COMPLETED_REVIEW_REQUIRED`，`ARTIFACT_VALIDATED` 不会自动升级为 `ACCEPTED`。本轮没有真实独立审查，因此任何演示计划仍应为 `REVIEW_REQUIRED`。

---

## 11. 发布包卫生（v0.2.5 P2）

源码包只带：

- `*.py`、`adapters/`、`tools/`；
- `configs/` 中默认禁用的示例；
- `state/allowances/EXAMPLE_PLAN_ALLOWANCE.json`（`allow=false`、`max_runs=0`）；
- `plans/P-DEMO-01/` 静态计划与虚构需求；
- `tests/`、README、实现报告、基线哈希和测试结果。

不携带：

- `allow=true` 的任何授权；
- `artifact_worker.enabled=true` 的任何配置；
- 真实 canary 路径；
- `T-CLI-DB-01` / `T-AUTO-DB-01` 历史任务配置或授权；
- `state/plans/`、`state/plan_runs/`、`state/cli_work/`、`state/tasks/`、`evidence/`、`.sqlite3` 运行时数据；
- 任何真实模型启动凭据。

发布包内 `SHA256SUMS.txt` 是逐文件内部清单；交付目录另有同名的交付清单，两者用途不同。

---

## 12. 测试

```powershell
$env:PYTHONHOME=$null
cd <解压目录>
python -B -X utf8 tests/run_all.py
```

测试全部使用标准库、临时目录和 fake adapter；不依赖真实用户目录、真实 CLI、历史数据库或账号凭据。测试结果写入 `TEST_RESULTS.json`，语义为 `MOCK_PASS`，不是真实模型通过。

v0.2.5/v0.2.6 新增覆盖包括：

- 计划修订一致性、PLAN.md 语义指纹、历史产物失效、需求变更、依赖变更；
- route_level / task_type / Profile / CLI Gate / Ledger 一致性；
- 分类数量边界、歧义集合精确匹配、未知需求、空步骤；
- 工具权限声明与 CLI argv 检查；
- 发布包配置安全检查；
- 人工验收权限、证据绑定、字符串身份不认证。

---

## 13. 已知限制

- 官方 CLI 没有文件系统沙箱，不能声称盲测独立；
- 官方 CLI 没有可靠的工具禁用机制，`TOOL_RESTRICTION_NOT_ENFORCED`；
- 不返回真实 token usage，固定 `UNKNOWN`；
- 并行仅限同一计划内的独立步骤；真实 CLI 并发默认关闭，L1 并行需要 adapter 显式声明能力；
- 未执行 L2/L3；
- 未启用原生 MCP 派发；
- 无独立内容审查能力；本轮没有真实审查证据时只能是 `REVIEW_REQUIRED`；
- Windows 独立用户/NTFS ACL/隔离环境只是后续方向，未实施、未改系统配置。

---

## 14. 版本边界

- 基线：v0.2.7 源码 ZIP，SHA-256 `ee84bec0cc18b10186256a7203637ff2461f77c4b8de649aa69c92d0377c2a04`，见 `BASELINE_SHA256.txt`。
- 本目录：v0.2.8 安全加固，不修改 v0.2.7 冻结目录及历史证据。
- 本轮模型预算为 0：没有启动豆包 CLI，没有真实模型调用；全部测试为 `MOCK_PASS`，`REAL_PASS=0`。

### v0.2.8 变更

- `plans.lease_epoch` 与 `plan_steps.owner_token/fence_epoch/attempt_id`；每次租约获取/接管递增 epoch。
- Worker 绑定 `(owner_token, epoch, attempt_id)`；关键状态写入校验当前 epoch/exact attempt，旧租约写入抛 `FenceViolation`。
- `recover_stale_step()` 置 `UNCERTAIN` 的同一事务递增 plan epoch 并清空 owner，旧 Worker 无法覆盖恢复结果；预算 reserved 保留。
- `Popen` 成功后、监控前持久化 `launch.json`（PID、启动时间、run_id、argv、cwd）；监控异常记 `MONITOR_EXCEPTION` 且 `process_started=True`。
- 已启动但结果不确定 -> `UNCERTAIN`，预算 `used=1/reserved=0`，不自动重放。
- `FakePlanAdapter` 固定 `is_mock_adapter=True`、`adapter_id="fake-plan-adapter"`，永远只产生 `MOCK_PASS`；adapter_id 自报不能作为真实身份。
- `REAL_CLI_ARTIFACT_PASS=PASS` 需可信 launch evidence、当前 run_id、CLI verdict 全部匹配；exit_code=0 本身不构成业务成功。
- `PLAN.md` 的 `plan_id`/`plan_version` 只从初始元数据块读取，正文伪造身份被拒绝；`版本修订` 全文纳入语义指纹。
- `revise_plan` 校验与写入同一 `BEGIN IMMEDIATE` 事务，并以旧 version/sha256/md_sha256 做 CAS；并发修订仅一个成功。
- 输入暂存逐组件检查 symlink、realpath/commonpath 逃逸、open 后 inode/realpath 复核；目标目录检查 symlink/逃逸，`mkstemp+os.replace` 原子落盘。
- 新增 15 项 v0.2.8 安全测试；全量 275 项 `MOCK_PASS`，0 failure/error/skip。

### v0.2.7 变更（历史）

- 新增 `plan_scheduler.py`：依赖计数 ready queue + 有界线程池；默认并发 1，最大 4。
- 独立步骤真实并发；依赖步骤只在其全部依赖 SATISFIED 后入队。
- 每个步骤在 worker 线程内使用独立 SQLite 连接、独立工作目录、独立 run/attempt 记录。
- 计划预算在 `BEGIN IMMEDIATE` 内原子预留；并发预留不会超过计划总额。
- `try_start_step` 以 `PENDING -> RUNNING` CAS + `start_token` 保证同一时刻只有一个启动者。
- 计划级单写者租约 + 心跳：两个调度器不能同时执行同一计划；存活调度器不会被短租约抢占。
- 进程死亡留下的 `RUNNING` 步骤只会返回 `RECOVERY_REQUIRED`，绝不自动重放；人工 `plan recover` 将其标记 `UNCERTAIN` 并保留预留额。
- 失败/UNCERTAIN 阻断其下游子树，无关分支继续执行；汇总按 `seq` 确定性排序。
- L1 并行接口存在但真实 CLI 默认关闭（`DoubaoAdapter.l1_parallel_capable = False`）。
- 新增 18 项并行/预算/CAS/崩溃恢复测试；原有 242 项回归全部通过（共 260 项，MOCK_PASS）。
- 本轮不启动真实模型、不连接 MCP、不修改用户机器配置。
