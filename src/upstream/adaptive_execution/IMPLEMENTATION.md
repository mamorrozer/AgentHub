# 实现说明（架构、复用面与设计取舍）

## 1. 总体结构

```
                 ┌─────────────────────────────┐
  CLI / V1.4 ──► │ AdaptiveOrchestrator        │
                 │  1 编译检查  2 基线测试      │
                 │  3 诊断 → 分类 → 修复任务    │
                 │  4 开轮(恢复点) → 执行节点    │
                 │  5 受影响测试 → 全量回归      │
                 │  6 收轮(接受/回滚) → 决策停止 │
                 └───────┬─────────────┬───────┘
                         │             │
                 plan_store(唯一状态)  Launch Broker(预算/attempt/lease/fence)
                         │             │
                 plan_scheduler.BoundedDagExecutor ── 本地 Worker / agy
```

关键原则：**状态只写一处**（V1.3 `plan_store`），自适应层只做“读状态 → 决策 → 写状态 + 证据”。

## 2. 模块职责

### paths.py
- 只读把 V1.3 的 `engine`、`antigravity/src`、release 根加入 `sys.path`，不做安装、不写文件。
- `baseline_fingerprint()` 对 `plan_store / plan_scheduler / plan_model / task_protocol / scope / antigravity commands / agy.exe` 做 SHA-256，随每次运行写入 `baseline_fingerprint.json`，用于证明复用的是未改动的基线。
- `python_executable()` 默认用 release 自带 `.venv`（3.13.14），避免与系统 Python 混用。

### policy.py
- `RepairPolicy` 是唯一的“停止条件”来源：轮次数、模型启动数、墙钟、同签名重复数、新增测试数、是否强制回归、测试/修复超时、并发、优先级。
- `BudgetView` 从 `plan_store.budget()` 读取真实账本，`evaluate()` 按固定优先级返回 `StopDecision`。
- `replay_uncertain=True` 在 `__post_init__` 直接报错——UNCERTAIN 不允许被配置成可重放。

### classify.py
- `parse_unittest` / `parse_pytest`：从 `FAIL:/ERROR:` 头、`File "x", line N`、断言文本还原失败用例与文件。
- `_boundary()` 只在**失败用例自身名字或断言文本**里匹配边界词（`boundary/edge_case/off-by-one/negative/overflow/underflow/边界/负数/空值/上限/下限/极值/越界`）。早期版本包含 `zero/empty`，导致所有含 `test_add_zero` 的普通失败被误判为边界，已修正并有回归测试。
- `classify_model_run`：killed/timeout → `UNCERTAIN`；无 exit code → `UNKNOWN`；exit≠0 → `CLIENT_ERROR`；exit=0 且无 diff → `REPAIR_NO_CHANGE`；exit=0 且有 diff → 无失败（成功）。
- `to_repair_tasks`：永远产出 `FIX_CODE`；仅当 `BOUNDARY_MISSING` 且策略允许时追加一个 `ADD_REGRESSION_TEST`。brief 里写死“只改 `src/`、禁改/删/跳过 `tests/`、禁特判输入”。
- `root_cause`：同签名轮次数、断言是否稳定、涉及文件、解释、3 条建议。

### integrity.py
- 基线快照：每个测试文件的 sha、每个 `test_*` 方法的源码 sha、文件级/总数级 asserts 与 skips。
- `compare_snapshots` 违规码：`TEST_FILE_DELETED / TEST_METHOD_DELETED / TEST_METHOD_MODIFIED / ASSERTIONS_REDUCED / TEST_SKIPPED / TEST_COUNT_REDUCED / TOTAL_ASSERTIONS_REDUCED / TOTAL_SKIPS_ADDED`。
- 新增测试方法/新文件是允许的（`added_tests` 用于报告），删除与削弱一律拦截。

### restore.py
- `RestorePoint.create()` 复制整个项目到 `<project>/.adaptive/restore/RND-NN`，`manifest.json` 记录每个文件的 sha 与大小（忽略 `__pycache__/.adaptive/.git/.venv/...`）。
- `changes()` / `diff_text()`：本轮改了哪些文件、unified diff 文本。
- `restore()`：恢复被改/被删文件、删除新增文件、清理 `__pycache__`、校验 sha，返回 `verified`。
- `snapshot_hashes` / `diff_hashes` 提供**节点级** diff：修复节点只凭自己改动判成功，避免"节点无改动但轮级 diff 非空"的误判（这是开发中修掉的一个真实 bug）。

### state.py
- `register()`：用 `plan_model.PlanSpec` + `create_or_get_plan` 建计划（version/objective/预算固化）。
- `register_node()`：V1.3 `revise_plan` 禁止增删步骤，所以动态节点用**同表 fenced INSERT**：校验 owner/epoch/lease 未失效 → `BEGIN IMMEDIATE` 插入 `plan_steps` → 记 `ADAPTIVE_NODE_REGISTERED`。不建新表、不加新状态。
- `claim()` → `try_start_step`（CAS PENDING→RUNNING + attempt_id）；`bind()` → `bind_fence`；`finish()` → `set_step_status`。
- `recover_orphan()` → `recover_stale_step`：RUNNING 遗留判 UNCERTAIN，绝不重放。
- 每个操作独立开 sqlite 连接，避免线程池共享连接。

### broker.py
`reserve → intent → authorize → confirm(pid, proof)` 四步封装，`release(start_prevented=True)` 用于“未真正启动”。`reconcile_launch()` 包装 V1.3 `reconcile_launch_budget`（要求无活跃租约）。

### executors.py
- `LocalRunner`：`compileall`、`unittest discover -s tests -t .`、按测试 id / 文件运行。
- `spawn_agy`：复用 `build_agy_cli_argv`（`--mode accept-edits`、`--print-timeout 300s`、禁 `--dangerously-skip-permissions/--auto/--yolo`），env 关闭自动更新；`finish_agy` 区分超时/被杀；`parse_agy_stdout` 取最后一条 JSON。
- `spawn_sleeper`：真实子进程，用于“进程被杀”路径。
- `apply_scripted_operations`：`create/replace/write/delete`，并拒绝越出项目根目录。

### prompt.py
单条 brief ≤4000 字：只允许改 `src/`、禁止改/删/跳过 `tests/`、禁止硬编码、禁 shell；附失败 kind、失败用例、断言、输出尾部、文件清单。

### scheduling.py
- `ResourceGovernor`：模型与项目两级信号量，统计峰值/总启动/等待时间。
- `run_projects`：按 priority 降序、线程池限 `project_concurrency`，单个项目异常收敛为 `ERROR` 结果，其他项目继续。

### orchestrator.py（主循环）
1. `prepare()` 注册 `STEP-01`（编译）、`STEP-02`（基线测试），并存基线测试快照 + 基线指纹。
2. `run()`：`recover_orphans` → `acquire lease` → `set_plan_status(RUNNING)` → `rehydrate`（从事件恢复历次轮次）→ `record_reconciliations`（把人工对账文件写成事件）→ `_loop`。
3. `_loop` 每步：取最新未处理失败（排除本轮来源节点与已对账节点）→ 判断确定性 → 预算决策 → `_open_round` → `_run_nodes`（`BoundedDagExecutor`，heartbeat 续租，依赖不满足调用 `mark_blocked`）→ `_close_round`。
4. `_open_round`：先建恢复点 `RND-NN`，再按分类任务注册修复/补测节点 + verify + regression，全部记 `ADAPTIVE_ROUND_OPENED`。
5. `_close_round`：抓本轮 diff、校验新增测试“在基线必须红”（在恢复点副本上跑）、integrity 比对；通过记 `ADAPTIVE_ROUND_ACCEPTED`，不通过 `restore()` 整轮回滚并记 `ADAPTIVE_ROLLBACK`。
6. `_finalize`：先写 `ADAPTIVE_FINALIZED` 与 `set_plan_status`，再读计划生成报告，保证 `report.plan_status` 与库里一致。

## 3. 关键设计取舍

| 问题 | 选择 | 原因 |
| --- | --- | --- |
| 动态加节点 | 同表 fenced INSERT + 审计事件 | V1.3 `revise_plan` 明确禁止增删步骤；不新建状态源 |
| UNCERTAIN 恢复 | 先 `PAUSED_RECONCILE` → 人工 disposition → `resume` 新开节点 | “不得自动重放”；预算只结算一次 |
| 脚本化执行器 | 只用于验收 fixture，证据里标 `executor_model=SCRIPTED_FIXTURE` | 不能冒充模型；真实场景用 agy |
| 修复成功后如何判 | 受影响测试 + 全量回归 + 测试集完整性三重校验 | 防止“改测试骗过流程” |
| 新补测试的合法性 | 必须先在基线为红 | 防止空洞测试（`STOPPED_TEST_QUALITY`） |
| 本地测试谁跑 | 本地 Worker（agy 在 headless 下 shell 被拒） | 权限现实 + 更可信的独立执行 |
| 节点成功判定 | 节点级 hash diff（`snapshot_hashes`） | 避免轮级 diff 误判 |
| 回滚粒度 | 整轮（项目级恢复点） | 修复是多文件协同，半回滚会留下不一致状态 |

## 4. 失败模式与防护

- **模型额度 429**：`exit=3` + `RESOURCE_EXHAUSTED` → 确定性 `CLIENT_ERROR`，不写预算、不误判成功（本轮真实遇到并按此处理）。
- **模型名非法**：`build_agy_cli_argv` 抛 `MODEL_INVALID` → 节点 `FAILED`，`launches_reserved` 释放，不消耗预算。
- **测试被删**：verify 节点 integrity 比对 → `STOPPED_INTEGRITY` + 回滚。
- **反复同错**：同签名达到上限 → 暂停 + 根因，不无限烧预算。
- **调度进程崩溃**：RUNNING 遗留 → UNCERTAIN，恢复后只能对账，不能重放。

## 5. 未采用方案（已否决）

- 用 `revise_plan` 增节点（被 V1.3 明令禁止）；
- 新建自适应专属状态表（会产生第二状态源）；
- 用 Codex / OpenAI 模型（任务禁止）；
- 让脚本化 fixture 冒充真实模型启动（证据污染）；
- 自动重放被杀进程（违反“先对账”）；
- 通过删除/跳过测试达成绿色（integrity 守卫会拦截）。
