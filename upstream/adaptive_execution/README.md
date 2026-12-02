# TASK42 · AgentHub 自主修复与动态任务调度

在 **AgentHub V1.3（只读基线）** 之上增加一层「失败 → 结构化修复任务 → 受影响测试 → 回归 → 有界停止」的自适应执行能力，复用 V1.3 已有的 `plan_store` 状态机、`BoundedDagExecutor`、Launch Broker、attempt/lease/fence 与预算账本，不新建业务状态源。

开发目录：`<dev-root>_parallel\adaptive_execution`
基线（不修改）：`<dev-root>\release\AgentHub_V1.3_Personal`

## 1. 能力与边界

能做的事：

- 解析编译错误、单测/pytest 失败、产物缺失、客户端错误、审查发现，转成 `FailureSignal`；
- 把可修复失败拆成 `FIX_CODE` / `ADD_REGRESSION_TEST` 两类有界节点；
- 每个修复轮先建**项目级恢复点**，失败整轮回滚到基线字节；
- 修复后只跑受影响测试，再跑全量回归，并比对测试集快照（禁止删测试、删方法、改断言、加 skip）；
- 连续同签名失败 → `PAUSED_REPEATED_FAILURE` 并输出根因与 3 条人工建议；
- `UNCERTAIN` / `UNKNOWN`（进程被杀、无退出码）→ `PAUSED_RECONCILE`，**不自动重放**，只在对账后新开节点继续；
- 多项目按优先级排序、按 `project_concurrency` / `model_concurrency` 限流，单项目异常不影响其他项目。

不做的事（硬边界）：

- 不改 V1.3 任何文件（有 `acceptance/check_release.py` 校验：7571 个核心文件全部与 `SHA256SUMS.txt` 一致）；
- 不使用 Codex / OpenAI 模型（模型 id 走 V1.3 `antigravity_worker.models` 白名单）；
- 不允许自动重放 UNCERTAIN（`RepairPolicy(replay_uncertain=True)` 直接抛错）；
- 不通过删测试、降断言、加 skip、伪造状态让流程"通过"（integrity 守卫会在验证节点直接判 `STOPPED_INTEGRITY` 并回滚）；
- 不引入企业级部署阶段。

## 2. 目录

```
adaptive_execution/
├── adaptive/                # 可合并源码（纯增量，不触碰 V1.3）
│   ├── paths.py             # 只读桥接 V1.3 + 基线指纹
│   ├── policy.py            # 次数/预算/超时/并发/停止条件
│   ├── classify.py          # 失败解析 → FailureSignal → 修复任务 → 根因
│   ├── integrity.py         # 测试集 AST 快照与违规比对
│   ├── restore.py           # 项目级恢复点（manifest + 字节回滚 + diff）
│   ├── state.py             # plan_store 写入封装（注册/节点/attempt/lease/预算）
│   ├── broker.py            # Launch Broker 四步 + 对账
│   ├── executors.py         # 本地编译/测试、agy 启动、脚本化 fixture
│   ├── prompt.py            # 单条受限修复 brief（≤4000 字）
│   ├── scheduling.py        # ResourceGovernor + run_projects
│   ├── orchestrator.py      # 主循环：诊断→开轮→执行→收轮→停止
│   └── cli.py               # run / status / resume 运维入口
├── acceptance/              # 可重复验收
│   ├── fixtures.py          # A1/A2/A3/A4/CLEAN 五类真实小项目
│   ├── run_acceptance.py    # A1–A6 脚本化端到端验收
│   ├── run_real_model.py    # 真实模型（agy）修复验收
│   └── check_release.py     # V1.3 只读校验
├── tests/                   # 51 个单元测试
├── acceptance_runs/<stamp>/ # 每次验收的 projects / state / results
├── state/                   # 默认共享状态（可选，默认落在项目 .adaptive/）
├── v14_adaptive.py          # 给 V1.4 用的桥：plan_repairs(context)
├── STATE_MAPPING.md
├── IMPLEMENTATION.md
└── DELIVERY.md
```

## 3. 运行前提

| 项 | 值 |
| --- | --- |
| Python | `<dev-root>\release\AgentHub_V1.3_Personal\.venv\Scripts\python.exe`（3.13.14） |
| agy | `<dev-root>\release\AgentHub_V1.3_Personal\tools\agy\bin\agy.exe`（1.5.20） |
| 平台 | Windows + PowerShell（本目录不依赖 Bash） |

所有命令在 `adaptive_execution` 目录下执行。

## 4. 快速开始

单元测试（51 个，约 18 秒）：

```powershell
& "<dev-root>\release\AgentHub_V1.3_Personal\.venv\Scripts\python.exe" -m unittest discover -s tests -t .
```

脚本化端到端验收（A1 代码错误 / A2 边界补测 / A3 持续失败 / A3b 次数上限 / A4 进程中断对账 / A5 多项目 / A6 删测试攻击）：

```powershell
& "<dev-root>\release\AgentHub_V1.3_Personal\.venv\Scripts\python.exe" acceptance\run_acceptance.py
```

真实模型修复验收（一次真实 agy 启动）：

```powershell
& "<dev-root>\release\AgentHub_V1.3_Personal\.venv\Scripts\python.exe" acceptance\run_real_model.py --model claude-sonnet-5-5-medium
```

V1.3 只读校验：

```powershell
& "<dev-root>\release\AgentHub_V1.3_Personal\.venv\Scripts\python.exe" acceptance\check_release.py
```

## 5. 运维 CLI

```powershell
$py = "<dev-root>\release\AgentHub_V1.3_Personal\.venv\Scripts\python.exe"

# 1) 真实模型修复（默认 agy）
& $py -m adaptive.cli run --project D:\path\to\proj --plan-id P-OPS-001 `
    --mode agy --model claude-sonnet-5-5-medium `
    --max-repairs 3 --max-launches 6 --json

# 2) 用脚本 fixture 复现（不花模型额度）
& $py -m adaptive.cli run --project .\acceptance_runs\demo\p1 --plan-id P-DEMO `
    --mode scripted --script .\fixture_script.json

# 3) 查看持久化状态（plan_store 真实状态 + 预算不变量 + 事件）
& $py -m adaptive.cli status --project D:\path\to\proj --plan-id P-OPS-001

# 4) 对账 UNCERTAIN 后继续（不重放）
& $py -m adaptive.cli resume --project D:\path\to\proj --plan-id P-OPS-001 `
    --step-id STEP-03 --attempt-id att-xxxx --run-id RUN-xxxx --started --pid 12345
```

退出码：`0` = COMPLETED，`1` = 需要人处理的暂停/停止，`2` = 策略参数非法。

## 6. 复用的 V1.3 接口（未改动）

- 状态：`plan_store.create_or_get_plan / try_start_step / set_step_status / bind_fence / block_pending_step / recover_stale_step / set_plan_status / record_event / events`
- 租约：`acquire_plan_lease / renew_plan_lease / release_plan_lease`
- 预算：`reserve_launch / record_launch_intent / authorize_process_start / confirm_launch / release_launch / reconcile_launch_budget / budget_report / budget_invariants`
- 调度：`plan_scheduler.BoundedDagExecutor`（`max_concurrency`、`l1_parallel=False`、`heartbeat`、`mark_blocked`）
- 模型：`personal.routing.recommend_kind("test_repair")`、`antigravity_worker.commands.build_agy_cli_argv`

动态加节点在 V1.3 公共 API 不可用（`revise_plan` 明令禁止增删步骤），因此采用**同表 fenced INSERT** 写 `plan_steps`，并记 `ADAPTIVE_NODE_REGISTERED` 事件审计。详见 `IMPLEMENTATION.md`。

## 7. 策略参数

| 参数 | 默认 | 含义 |
| --- | --- | --- |
| `max_repairs` | 3 | 最多修复轮数 |
| `max_model_launches` | 6 | 计划级启动预算（写进 V1.3 `total_launches`） |
| `max_wall_seconds` | 900 | 墙钟上限 |
| `max_consecutive_same_signature` | 2 | 同签名连续轮次上限 → 暂停 + 根因 |
| `max_new_tests` | 1 | 每轮最多新增回归测试 |
| `require_regression` | True | 是否强制全量回归节点 |
| `allow_add_regression_tests` | True | 边界类失败是否允许补测 |
| `require_new_test_red_on_baseline` | True | 新测试必须先在基线为红 |
| `test_timeout_seconds` / `repair_timeout_seconds` | 180 / 300 | 本地测试 / 模型单次启动超时 |
| `project_concurrency` / `model_concurrency` | 1 / 1 | 多项目与模型并发上限 |
| `priority` | 5 | 多项目调度优先级（大者先跑） |
| `replay_uncertain` | False（不可开启） | UNCERTAIN 禁止自动重放 |

## 8. 证据与状态位置

- 计划库：`<state_root>/state/plans/plan_state.sqlite3`（V1.3 唯一业务状态源）
- 证据：`<state_root>/evidence/<plan_id>/`
  - `baseline_tests.json`、`baseline_fingerprint.json`（V1.3 核心 SHA + 策略快照）
  - `steps/STEP-XX.json`（每节点：命令、prompt、diff、model_result、signal）
  - `rounds/RND-NN/`：`failure.json`（本轮输入失败）、`diff.patch`（本轮文件差异）、`result.json`
  - `reconcile/STEP-XX.json`（人工对账存证）
  - `report.json` / `status.json`（最终报告与终态）
- 默认 `state_root = <project>/.adaptive`；验收与多项目用独立 `state_root`，避免互相污染。

## 9. 与 V1.4 的接入

`v14_adaptive.py` 提供 `plan_repairs(context) -> {"repairs": [...], "source": "TASK42_ADAPTIVE"}`：V1.4 只要把失败步骤的 `step_id / reason_code / error / agent / model / attempt` 传进来，即可得到安全、有界、带禁止项的修复提案；`UNCERTAIN/UNKNOWN/预算耗尽` 的步骤会被直接跳过（不生成重放提案）。

需要完整闭环（真实执行 + 测试 + 回滚）时，直接用 `AdaptiveOrchestrator` 或 `adaptive.cli`。

## 10. 常见问题

- **`RESOURCE_EXHAUSTED / 429 Individual quota reached`**：agy 账号额度用尽，属于外部限制；换有额度的模型 id（如 `claude-sonnet-5-5-medium`），或等额度重置。这类失败会被判为 `CLIENT_ERROR`（确定性），不会污染预算账本。
- **`MODEL_INVALID: illegal model identifier`**：模型名必须是 V1.3 白名单 id（如 `claude-sonnet-5-5-medium`），不是 agy 展示名（`Claude Sonnet 5.5 (Medium)`）。
- **`PAUSED_RECONCILE` 之后怎么办**：先看 `steps/<step>.json` 的 `pid / argv / command`，确认进程是否真的启动过，再用 `adaptive.cli resume` 记录对账并继续；预算只结算一次，不会重放。
- **`STOPPED_TEST_QUALITY`**：新补的回归测试在基线上没有变红，说明它没真正钉住缺陷，整轮已回滚。
- **`STOPPED_INTEGRITY`**：测试文件被删/改/加 skip，整轮已回滚，需人工检查 prompt 或模型行为。
