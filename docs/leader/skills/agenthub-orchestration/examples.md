# AgentHub Orchestration — 工作流示例

配套 `SKILL.md`。三个示例覆盖：简单文档任务、多 Agent 并行修复、高难度架构升级 + 独立审查。
所有工具名均为 `r17/b05-integration` 真实工具；模型 ID 为 catalog 真实 ID（口语别名见 SKILL.md §4）。示例中的输出/证据是**格式示例**，非真实运行结果（SYNTHETIC，未发起真实模型调用）。

---

## 示例 1：简单文档任务（低能力 Flash 档）

**用户目标**："给 `docs/QUICKSTART.md` 增加一个'离线安装'小节，说明用随包 wheels 安装，别联网。"

**判定链路**：写单个文档文件 → 不是确定性校验（要组织文字）→ 单模块 → 命中 SKILL.md §3 第 2 类 → 低能力 Flash 档，1 个叶子 worker，不建 DAG。

**塑形（低能力模型：精确文件范围 + 输入输出 + 步骤 + 测试）**：
```
goal: 在 docs/QUICKSTART.md 末尾新增"## 离线安装"小节
file_scope:
  allow: [docs/QUICKSTART.md]        # 只允许改这一个文件
  deny:  [README.md, docs/*其他*]    # 其他文件一律不动
input:  README.md 中"首次安装用随包 wheels/ 离线装"的既有表述（只读参考）
output: docs/QUICKSTART.md（原地修改；不新建文件）
steps:
  1. 读取 docs/QUICKSTART.md 现有结构，确认小节插入位置
  2. 参考 README.md 既有措辞，写 3-6 行"离线安装"说明
  3. 只使用 <install-root>、wheels/ 等占位，不写本机绝对路径
test:
  - git diff --name-only 结果必须只有 docs/QUICKSTART.md
  - 不出现本机绝对路径（禁止盘符根路径与用户主目录路径，统一用 <install-root> 占位）
worker: 单叶子，planning_depth=1，allow_sub_planning=false
model: deepseek-v4.1-flash   # WB 低能力档真实 ID
```

**执行**：
```
1. ah_status → ah_authorize_check                       # 探一次，确认 trust-root/owner/额度
2. ah_dispatch_task(specs=上面的塑形)                     # 单任务，不用 parallel
3. 主控继续其他工作（例如准备示例 2 的输入清单）          # 不空等
4. ah_task_status → 终态 COMPLETED
5. ah_run_local_check(test=上面两条)                     # Local 复验，0 模型调用
6. Leader 核对 diff 仅一个文件 + Local 测试通过 → 验收
```

**验收**：Leader 看 `git diff --name-only` + Local 检查结果（独立证据 = Local 执行的 exit code）。缺任一不通过。
若返回 `UNCERTAIN`：报告并 `agenthub_reconcile`，**不重放**。

---

## 示例 2：多 Agent 并行修复工程问题

**用户目标**："修复 R17 编排层三处独立问题：A 模块额度门、B 模块状态映射、C 模块资源绑定，各自有独立测试和文件范围。"

**判定链路**：3 个互不依赖的模块、文件范围不重叠、Git HEAD 干净 → 命中 §3 第 3 类 → 并行 Worker。但先确认复杂度：若只是 3 个独立小修且低风险，优先 `ah_parallel_dispatch`（Worker MCP，轻量）；若需要 DAG 治理/续做/高风险，走 Controller `agenthub_create_task` + 一次 `agenthub_dispatch_batch(wait=true)`。此处按"独立小修 + 各自有测试"选 Worker MCP 轻量路径；Controller 路径在示例 3 展示。

**并行前置检查（必须全部满足，否则降级为串行）**：
- 三个任务文件范围完全不重叠（`git diff --name-only` 可证明）
- Git HEAD 干净（无未提交改动）
- 每个任务自带独立测试命令
- 并行度 ≤ `modes.json` `max_parallel`（daily_dev=2 / complex_eng=3；此处 3 个用 complex_eng 上限）

**三条塑形（每条都给精确范围/输入输出/步骤/测试）**：
```
task A — 额度门
  allow: [agenthub_model_router/resources.py, tests/test_r17_b10_a.py]
  input:  config/quota_policy.json（QUOTA_UNKNOWN 语义）
  goal:   QUOTA_UNKNOWN 对非 local worker fail-closed，UNKNOWN 不写成 0
  test:   python -m unittest tests.test_r17_b10_a -q

task B — 状态映射
  allow: [agenthub_orchestration/compat.py, tests/test_r17_b10_b.py]
  input:  leader/contracts/controller_mcp_contract.json status_semantics
  goal:   UNCERTAIN → replay_allowed=false, reconcile_required=true
  test:   python -m unittest tests.test_r17_b10_b -q

task C — 资源绑定
  allow: [agenthub_orchestration/resources.py, tests/test_r17_b10_c.py]
  input:  agenthub_model_router/catalog.py 绑定规则
  goal:   Carbon 绑定必须显式选择，自动路由返回 CARBON_AUTO_ROUTE_FORBIDDEN
  test:   python -m unittest tests.test_r17_b10_c -q
```

**执行**：
```
1. ah_status → ah_authorize_check                       # 探一次
2. ah_run_local_check(基线测试)                          # Local 先跑当前 HEAD，确认基线绿
3. ah_parallel_dispatch(tasks=[A,B,C], max_parallel=3)  # 一次派 3 个独立任务
4. 主控继续其他工作（写集成测试、准备验收清单）           # 非阻塞
5. ah_task_status 逐个查终态
6. 收集：三条各自 test exit code + git diff（独立证据 = 每个 Local 测试的真实 exit code）
7. Leader 验收：
   - 三条 diff 文件范围无交叉（并行不冲突）
   - 三条测试全绿
   - 若某条 FAILED：只看 bounded evidence 修复，≤2 轮
   - 若某条 UNCERTAIN：报告，不重放，交人工 reconcile
8. 全绿后 ah_run_local_check(全量关键子集)              # 集成层复核（独立证据）
```

**不盲目追求数量**：若只有 A、B 两个真实独立项，就派 2 个，不硬凑第 3 个；若 C 依赖 A 的产出，则 C 不进并行批次，改在 A 完成后串行。

---

## 示例 3：高难度架构问题升级 + 独立审查

**用户目标**："评估已合并的双层 MCP 在统一 OrchestrationRouter 下还剩哪些风险，以及通用异步模型作业能否开放。"

**判定链路**：跨模块架构权衡 + 一致性 + 仍存在未证明接口（`b03.async_submit` / `mcp.entry_parity`）→ 命中 §3 第 5 类 → 高能力档升级；且结论需独立审查（第 5 条验收门槛）。

**关键边界（先钉死，防止高能力模型越界）**：
```
goal: 评估双层 MCP 合并后的剩余风险与通用异步作业开放条件，输出决策报告
boundaries:
  - 只读分析，不改任何代码、不改公共编排契约、不改其他 Leader Skill
  - OrchestrationRouter / Agent Task Contract / WorkerExecutor 已是内部真实接口（r17/e01-convergence），
    但只能称"内部接口"，不得写成 Leader 可直接调用的 MCP 工具
  - b03.async_submit（通用异步模型作业）与 mcp.entry_parity（双入口端到端一致）
    仍未被证明，必须标注"目标接口/未验收"，不得写成已存在能力
  - 必须区分 ah_* 9 个、agenthub_* 21 个、治理作业 6 个真实工具，不得虚构工具名
  - 必须回答：Neon 默认 / Carbon 显式选择 在统一层如何保持
  - 必须回答：Local-first、UNCERTAIN 不重试、Worker 不递归 Leader 如何保持
acceptance:
  - 列出当前真实工具清单及源码路径
  - 给出 ≥2 个开放通用异步作业方案的权衡（兼容性/迁移成本/权限门禁）
  - 给出推荐方案 + 明确的前置条件
  - 报告 UTF-8，结构化，标注 REAL/SYNTHETIC/NOT_RUN
model: gpt-6.1-sol        # 高能力档真实 ID；用户口语"GPT Extra"落到此真实 ID
upgrade_approval: 需用户显式批准（除非用户已指定高能力档）
```

**执行（Controller MCP 治理路径）**：
```
1. agenthub_client_capabilities(include_models=false)    # 探一次
2. agenthub_project_locate → agenthub_read_project(with_handoff=false)
   → agenthub_sessions                                   # 查可续 session
   （可续且无 UNCERTAIN → agenthub_resume；否则新 session）
3. agenthub_read_memory(limit=5)                         # 只读最近 5 条，不塞全历史
4. agenthub_create_task(goal=上面的 goal, boundaries=..., specs 不传：
   用户给的是目标不是计划，允许一次规划；但规划结论仍受 boundaries 约束)
5. agenthub_dispatch_batch(wait=true)                    # 一次等待
6. 主控继续其他工作（整理当前真实工具清单、准备独立审查输入）# 非阻塞
7. 收集：agenthub_get_status(brief=true)
        + agenthub_get_artifacts(include_content=false)  # 只取 summary
8. 独立审查（关键：结论不由执行者自证）：
   再派一个独立 worker（可用不同档，如 gemini-4-neon-medium），
   输入 = 架构报告 + 真实工具白名单（SKILL.md §1），
   任务 = 逐条核对报告里的工具名是否真实存在、目标接口是否被误写为已接通、
          Neon/Carbon/Local-first/UNCERTAIN/anti-recursion 是否被正确保留。
   独立证据 = 审查 worker 的逐条核对结果（另一实体产出）。
9. Leader 验收（双门槛）：
   - Leader 判断：报告满足全部 acceptance
   - 独立证据：审查 worker 未发现虚构工具/误标已接通
   两者缺一 → 不通过，按 bounded evidence 迭代 ≤2 轮
10. agenthub_summarize                                   # 精简结果，含实际模型 ID 与证据引用
```

**若出现 UNCERTAIN**：架构任务中途取消/超时 → 不重放，`agenthub_get_execution_evidence(kind=summary)` 查原因，`agenthub_reconcile` 人工对账后再决定是否重派（重派是新任务，不是 replay）。
**若权限不足**：报告 `BLOCKED` + reason_code（如缺少 trust-root 授权、额度 UNKNOWN），停止，不绕行到未授权模型。
