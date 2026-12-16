# AgentHub MCP 工具指南（Worker MCP `agenthub-mcp` / 原有 9 项工具详解）

> **源码接入**　客户端的 command 请指向 `<AGENTHUB_ROOT>/scripts/bin/agenthub-mcp.cmd`。从旧源码升级时需更新这一项。Windows 发布包仍提供根目录入口。工具清单以当前服务的 `tools/list` 为准，下文为早期预览版本记录。

以下记录对应早期预览版的 MCP 服务：`agenthub-mcp`（`SERVER_INFO.version = 0.6.0-cost-router`），
协议版本 `2025-06-18`，同时接受 `2024-11-05` / `2025-03-26` / `2025-11-25` 的 `initialize`。

事实来源（修改本文件前请先核对这三处，不要以旧文档为准）：

| 内容 | 唯一来源 |
| --- | --- |
| 工具名、参数、枚举、默认值 | `agenthub_workers/agenthub_mcp.py` 的 `TOOL_DEFINITIONS`（前 8 个） |
| 第 9 个工具 `ah_parallel_dispatch` 的 schema | `agenthub_workers/parallel_dispatch.py` 的 `definition()`，运行时追加进 `TOOL_DEFINITIONS` |
| 授权/信任根/预算门控 | `agenthub_workers/trust_policy.py`、`agenthub_workers/owner_lease.py`、`agenthub_workers/provider_cli.py` |

本文的参数与返回值标注为 **REAL** 的部分，来自 2026-12-15 在 CPython 3.12 上对该源码树执行的本地
stdio JSON-RPC 调用（`initialize` → `tools/list` → `tools/call`），**没有发起任何付费模型请求**。

## 0. 工具面边界：本文只讲 Worker MCP 的 9 个工具

产品里有**两套互不相同的 MCP 服务**，工具数量不能互相替代，也不能把全产品 MCP 工具总数说成 9：

| 入口 | 服务名（`SERVER_INFO`） | 工具面（实测） | 说明 |
| --- | --- | --- | --- |
| `agenthub-mcp.cmd`（本文） | `agenthub-mcp` / `0.6.0-cost-router` | **9 个** `ah_*` | Worker / 编排面：状态、授权、本地检查、审查、派单、并行派单、工作流、任务状态 |
| `python -m personal.controller.mcp_server` | `agenthub-controller-mcp` | **21 个** `agenthub_*`；`AGENTHUB_MCP_PROFILE=readonly` 时 **13 个** | 旧 Controller 面：`agenthub_list_projects`、`agenthub_create_task`、`agenthub_dispatch_batch`、`agenthub_sessions`、`agenthub_memory_handoff`、`agenthub_project_*`、`agenthub_get_execution_evidence` 等 |

实测（2026-12-15，本地 stdio `tools/list`）：Worker MCP = 9，Controller MCP 默认 = 21，`readonly` 配置 = 13。
两套可以同时挂到同一个客户端，但工具名、参数、授权模型各自独立；**本文不描述 `agenthub_*` 那一套**，
也不代表它的工具数量。

## 1. 启动与连接

### 1.1 Windows 启动器（推荐）

```bat
:: 在 AgentHub 程序根执行；先声明数据根（见 INSTALL_AND_USAGE_zh.md 第 4 节）
set "AGENTHUB_DATA_DIR=<DATA_ROOT>"
agenthub-mcp.cmd
```

`agenthub-mcp.cmd` 只是转发到 `-m agenthub_workers.agenthub_mcp` 的 stdio 入口：有 `.venv` 用 `.venv`，
否则用 `py -3.12`，再否则用 PATH 上的 `python`。它自己**不写任何文件**，也不会拉起面板或服务。

### 1.2 客户端配置

```json
{
  "mcpServers": {
    "agenthub": {
      "command": "<AGENTHUB_ROOT>\\scripts\\bin\\agenthub-mcp.cmd",
      "args": [],
      "env": { "AGENTHUB_DATA_DIR": "<DATA_ROOT>" }
    }
  }
}
```

不用 `.cmd` 时可以直接起 Python（跨平台或自定义环境）：

```json
{
  "mcpServers": {
    "agenthub": {
      "command": "<PYTHON_EXE>",
      "args": ["-B", "-X", "utf8", "-m", "agenthub_workers.agenthub_mcp"],
      "env": {
        "AGENTHUB_DATA_DIR": "<DATA_ROOT>",
        "PYTHONPATH": "<AGENTHUB_ROOT>;<AGENTHUB_ROOT>/src;<AGENTHUB_ROOT>/client_integration/src;<AGENTHUB_ROOT>/antigravity/src"
      }
    }
  }
}
```

模板：`config/templates/agenthub_mcp.mcp_config.json`。

### 1.3 接入前必须先有数据根

`tools/list` 不读数据根，所以没配置也能列出 9 个工具；但任何涉及信任根/租约的调用都会拒绝。
实测（未声明可用数据根时）`ah_status` 返回：

```json
{ "host_trust": { "ok": false, "code": "DATA_ROOT_MISSING",
                  "detail": "data root unavailable: ... （不会静默创建）" },
  "model_requests": 0 }
```

正确顺序：`install.cmd` → `wizard.cmd --data-root <绝对路径>` → 再让客户端接入 MCP。

注意：全新数据根在 0.6.1 上当前受 R15 记录的 **AF05 初始化阻断**影响（修复由 A07 进行中，见
`INSTALL_AND_USAGE_zh.md` 第 0 节）。因此本版接入 MCP 应使用**已存在且可用的数据根**；
`wizard.cmd` 报 AF05 相关拒绝时不要绕过，也不要用空目录反复重试。

## 2. 9 个工具总览（仅 `agenthub-mcp`）

| 工具 | 作用 | 是否写状态 | 模型请求（典型） |
| --- | --- | --- | --- |
| `ah_status` | Host Trust / provider 钉扎 / 租约 / 信任根 / 实时额度 | 否（只写额度缓存） | 0 |
| `ah_authorize_check` | 判定某工程+provider+model 是否已满足全部门控 | 否 | 0 |
| `ah_run_local_check` | 运行白名单内的本地测试/构建命令，返回精简失败摘要 | 否 | 0 |
| `ah_review_git_diff` | 自动推导 git diff + 依赖，跨模型独立审查并写报告 | 写报告文件 | 0（拦截/`dry_run`）或 1 |
| `ah_read_review_report` | 读取工程内审查报告（带穿越/符号链接拦截） | 否 | 0 |
| `ah_dispatch_task` | 派发受控编码/补测试/定点修复任务 | 写入工程 | 1（`dry_run`/预检失败为 0） |
| `ah_parallel_dispatch` | 2–4 个互斥任务并行派单，成功才建本地候选分支 | 建本地分支 | 默认 `dry_run=true`，即 0 |
| `ah_workflow_run` | 异步多阶段工作流（实现→本地验证→独立审查→可选返工） | 写入工程 | 0（`dry_run`）或多次 |
| `ah_task_status` | 轮询 `ah_workflow_run` 的 run 状态 | 否 | 0 |

## 3. 工具参考

以下每个参数名、类型、枚举、默认值均与 `tools/list` 实际返回一致。

### 3.1 `ah_status`

无必填参数。

| 参数 | 类型 | 说明 |
| --- | --- | --- |
| `project` | string，可选 | 顺带检查某个工程根的状态 |

返回（REAL，键名即实际返回键）：
`schema=agenthub.mcp.status/1`、`ok`、`read_only`、`host_trust`、`providers`、`project`、`leases`、
`trust_roots`、`live_quota`、`next_steps`、`model_requests=0`。

- `providers` 里能看到钉扎是否一致（`pin_sha256` 与 `sha256`、`pin_ok`）与 `auth_state`（常见 `UNVERIFIED`）。
- `live_quota` 来自本机钉扎的 `agy.exe usage`（隔离采集 + 60 秒本地缓存），取不到时给状态而不是编造数字。
  这是 `ah_status` 唯一的落盘副作用：`<DATA_ROOT>\cache\agy_usage.json`；任务账本与授权状态都不改。
- `trust_roots: []` + `leases: []` 表示还没做任何一次性授权，这是默认状态，不是错误。

### 3.2 `ah_authorize_check`

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `project` | string | 必填 | 目标工程根目录 |
| `provider` | enum `antigravity-cli` \| `codex` | `antigravity-cli` | 目标供应商 |
| `model` | string | `claude-sonnet-5-5-medium` | 目标模型 |
| `operation_kind` | enum `readonly_review` \| `coding` | `readonly_review` | 只读审查走 Tier 0，编码走 Tier 1 |

返回：`authorized`、`auth_tier`（`TIER_0` / `TIER_1` / `TIER_2`）、`auth_source`、`reason_code`、`blockers[]`、
`gates{prerequisites_ok, policy_ok, worker_ok, lease_ok, budget_ok}`、`lease`、`trust_root`、`daily_budget`、
`budget`、`owner_action_command`、`model_requests=0`。

未做一次性授权时（REAL）：

```json
{ "authorized": false,
  "auth_tier": "TIER_2",
  "reason_code": "QUICKSTART_REQUIRED",
  "blockers": ["QUICKSTART_REQUIRED", "PROJECT_POLICY_NOT_AUTHORIZED",
               "WORKER_PROFILE_NOT_AUTHORIZED", "OWNER_LEASE_REQUIRED",
               "LAUNCH_BUDGET_EXHAUSTED"],
  "owner_action_command": "provider-setup.cmd quickstart --provider antigravity-cli",
  "model_requests": 0 }
```

把 `owner_action_command` 原样交给业主在**真实交互式终端**执行，是这个工具唯一正确的“下一步”。

### 3.3 `ah_run_local_check`

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `project` | string | 必填 | 工程根目录；含 `..` 或越出信任根直接 BLOCKED |
| `command` | string 或 string[] | 必填 | 白名单内的可执行名 + 参数 |
| `subdir` | string，可选 | — | 工程内相对工作目录；含链接或越界即 BLOCKED |
| `allowed_commands` | string[]，可选 | — | 本次额外放行的**裸可执行名** |
| `timeout` | integer 1–600 | `120` | 超时秒数 |
| `max_chars` | integer 256–32000 | `4000` | 摘要字符预算 |

返回 `schema=agenthub.mcp.local-check/1`：`ok`、`status`（`PASSED` / `FAILED` / `BLOCKED` / `TIMEOUT`）、
`exit_code`（超时 124，找不到可执行 127）、`command`、`project`、`cwd`、`failed_cases[]`、`summary`、
`truncated`、`raw_output_chars`、`duration_ms`、`model_requests=0`。

白名单内置：`pytest`、`python`、`cmake`、`ctest`、`ninja`、`msbuild`、`cargo`、`npm`、`tsc`、`ruff`、`mypy`、
`git` 等；`python` 只允许 `-m` 安全模块（`pytest` / `unittest` / `compileall` / `ruff` / `mypy` …）；
`git` 只允许 `status` / `diff` / `log` / `show` / `rev-parse`。`cmd`、`powershell`、`curl`、`del`、`taskkill` 等
一律硬拒绝。工程自带 `.venv` 时会自动前置到 `PATH`。

示例（REAL）：

```json
{ "name": "ah_run_local_check",
  "arguments": { "project": "D:\\work\\demo", "command": ["git", "rev-parse", "--short", "HEAD"] } }
```

```json
{ "ok": true, "status": "PASSED", "exit_code": 0,
  "command": ["git", "rev-parse", "--short", "HEAD"],
  "failed_cases": [], "summary": "785e6d8", "truncated": false,
  "raw_output_chars": 7, "duration_ms": 125, "model_requests": 0 }
```

### 3.4 `ah_review_git_diff`

`project` 必填。可选：`base_ref`、`focus`、`extra_inputs[]`、`review_artifact`（默认 `outputs/review_report.md`）、
`provider`（`auto`/`antigravity-cli`/`codex`，默认 `auto`）、`model`（默认 `auto`）、
`risk`（`low`/`medium`/`high`/`critical`，默认 `low`）、`max_files`（24，1–100）、
`max_total_bytes`（524288，1024–8388608）、`include_deps`（true）、
`dep_summary_mode`（`summary`/`full`，默认 `summary`）、`force_refresh`（false）、`timeout`（180，1–600）、
`dry_run`（false）。

- `dry_run: true` 只核验授权并返回将要送给模型的上下文，**不发模型请求**。
- 默认按本地指纹缓存复用结果；`force_refresh: true` 才会强制重新审查。
- 无有效信任根/租约时为 `BLOCKED`，报告不会生成。

### 3.5 `ah_read_review_report`

`project` 必填；`report_path`（默认 `outputs/review_report.md`）、`max_chars`（24000，256–65536）、
`severity_filter`（`all`/`high`/`high_medium`/`medium`/`low`，默认 `all`）。
只读、纯本地：越界路径、符号链接、敏感文件名一律拒绝。

### 3.6 `ah_dispatch_task`

必填：`project`、`prompt`、`expected_artifacts[]`（至少 1 项，工程内相对路径）。

可选：`task_kind`（`coding`/`add_tests`/`targeted_fix`/`docs`/`format`/`log_summary`，默认 `coding`）、
`risk`（默认 `low`）、`inputs[]`、`from_git_diff`（true）、`base_ref`、`include_deps`（true）、
`dep_summary_mode`（`summary`）、`max_files`（24）、`max_total_bytes`（524288）、
`provider`（`auto`）、`model`（`auto`）、`effort`（`low`/`medium`/`high`）、
`precheck_command`、`precheck_subdir`、`precheck_timeout`（120）、`precheck_max_chars`（3000）、
`timeout`（180）、`dry_run`（false）。

- `precheck_command` 会先跑一次**0-Token** 本地检查；失败时把精简失败摘要注入任务提示，不发起模型请求。
- `expected_artifacts` 是验收边界：产出不符或越界都判失败，不会“差不多就算过”。
- 工程必须已获授权：位于已签名信任根内（Tier 0/1），或持有有效的 Ed25519 owner 租约
  （`auth_source=owner_lease`、`auth_tier=EXPLICIT_LEASE`）；两者都没有就 `BLOCKED` 并给出 `owner_action_command`。

### 3.7 `ah_parallel_dispatch`

必填：`project`、`tasks`（2–4 项）、`regression_command`（必须以 `python -m unittest` 或 `python -m pytest` 开头）。

`tasks` 每项字段：`prompt`、`expected_artifacts`（必填）、`inputs`、`task_kind`、`risk`、`provider`、`model`、
`effort`、`timeout`。

`dry_run` **默认 `true`**，即默认只出计划不调模型。

行为边界（源码读得，非推测）：
- 只在**干净 Git HEAD** 上启动，HEAD 变动或有已跟踪改动直接拒绝（`HEAD_CHANGED_OR_TRACKED_CHANGES`）。
- 各任务的 `expected_artifacts` 必须互不重叠，重叠即 `OVERLAPPING_OUTPUTS`；`inputs` 必须是 git 已跟踪的常规文件
  （否则 `INPUT_NOT_FILE`）。
- 合并后先在 detached worktree 的合并提交上跑 `regression_command`，全绿才在工程里创建本地分支
  `agenthub/<run_id>`（状态 `CANDIDATE_READY`）；失败不落分支。
- unittest 需要 `Ran N tests` 且通过数大于跳过数、pytest 需要 `N passed`，否则 `NO_EXECUTED_TESTS`——
  0 项或全部跳过不算通过。
- 同步返回，不会后台跑；真实合并/推送仍需人工。

### 3.8 `ah_workflow_run`

仅 `project` 必填。常用可选：`prompt`、`expected_artifacts[]`、`inputs[]`、`from_git_diff`（true）、`base_ref`、
`include_deps`、`dep_summary_mode`、`max_files`、`max_total_bytes`、`review_only`（false）、
`review_artifact`、`review_focus`、`verify_cmd`、`verify_timeout`（120）、`auto_repair`（false）、
`escalation_threshold`（2，1–5）、`task_kind`、`risk`、`provider`、`implement_model`（`auto`）、
`review_model`（`auto`）、`effort`、`precheck_command`/`precheck_subdir`/`precheck_timeout`/`precheck_max_chars`、
`timeout`、`dry_run`。

立即返回 `run_id` 与 `poll_tool: ah_task_status`，不会阻塞等待。返工轮数有硬上限（默认 3 轮，
MCP 面不暴露该参数），超限即 `REWORK_CIRCUIT_BREAKER` 并交回人工，不自动扩大预算。

### 3.9 `ah_task_status`

`run_id` 可选（省略即列出最近 run）、`include_stages`（默认 true）。只读、0 模型请求；返回阶段进度、
完成状态与最终报告路径。

## 4. 最小使用流程（推荐顺序）

**第 1 步：看事实。**

```json
{ "name": "ah_status", "arguments": {} }
```

关注 `host_trust.ok`、`providers.*.pin_ok`、`trust_roots`、`leases`、`live_quota`、`next_steps`。
`next_steps` 就是当前缺什么、该跑哪条命令（REAL 示例：`provider-setup.cmd trust init --profile local-owner --yes-ack ...`、
`provider-setup.cmd probe --provider antigravity-cli`、`provider-setup.cmd pin-sync --provider codex`）。

**第 2 步：判定授权。**

```json
{ "name": "ah_authorize_check", "arguments": { "project": "D:\\work\\demo" } }
```

`authorized: false` 时照 `owner_action_command` 在真实终端补齐；补齐前不要尝试 `ah_dispatch_task`。

**第 3 步：0-Token 自检。**

```json
{ "name": "ah_run_local_check",
  "arguments": { "project": "D:\\work\\demo",
                 "command": ["python", "-m", "unittest", "discover", "-v"],
                 "max_chars": 1600 } }
```

`status: PASSED` 且 `model_requests: 0` 再往下走；`FAILED` 就看 `failed_cases` 与 `summary` 定点修，
不要把整个日志倒进模型上下文。

**第 4 步：只有确认需要模型时才派单。** 先 `dry_run: true` 看计划和上下文体积，再决定是否真跑。

## 5. 授权模型（默认离线）

一次性业主准备（都在真实交互式终端，0 模型请求）：

```bat
provider-setup.cmd quickstart --provider antigravity-cli
provider-setup.cmd trust-root add "<TRUST_ROOT>" --provider antigravity-cli --daily-limit 50 --json
provider-setup.cmd trust-root list --json

:: 只授权单个工程时的替代路径：签发有时限的 owner 租约
provider-setup.cmd authorize --project "<PROJECT>" --provider antigravity-cli --model claude-sonnet-5-5-medium --grant-launches 10 --hours 8 --json
```

三级门控（源码 `trust_policy.py`）：

| 层级 | 覆盖范围 | 是否需 TTY |
| --- | --- | --- |
| Tier 0 | 只读工具；信任根内、`auto_allow_models` 内的只读审查 | 否（计入每日额度） |
| Tier 1 | 信任根内、不涉外部网络/远端推送的常规编码 | 否（计入每日额度，写审计） |
| Tier 2 | 信任根外、路径/符号链接逃逸、未放行模型、额度耗尽、敏感路径、远端推送 | 是，fail-closed |

常见的拒绝码：`OUTSIDE_TRUST_ROOT`、`PROVIDER_NOT_IN_TRUST_ROOT`、`MODEL_REQUIRES_TIER2_TTY`、
`DAILY_AUTO_LIMIT_EXHAUSTED`、`QUICKSTART_REQUIRED`、`PATH_TRAVERSAL_REFUSED`、`COMMAND_BLOCKED`。

## 6. “0-Token”指的是什么

准确含义只有一条：**AgentHub 侧的这条本地路径不发模型请求**，返回里带 `model_requests: 0`。

它**不代表**上层 AI 客户端那一轮不消耗 Token——客户端的推理、上下文重组、多轮往返都由客户端自己计费，
AgentHub 无法也从不宣称替客户端省掉这些。同理，`ah_status`、`ah_task_status`、`ah_read_review_report`、
`ah_run_local_check`、`tools/list` 是 0 模型请求；`ah_review_git_diff`（非 dry_run）、`ah_dispatch_task`、
`ah_workflow_run` 会真实消耗供应商额度。

## 7. 明确边界

- 本文的“9 个工具”只指 Worker MCP `agenthub-mcp`；旧 Controller MCP（`agenthub-controller-mcp`，
  默认 21 个 / `readonly` 13 个 `agenthub_*` 工具）是另一套矩阵，见第 0 节。
- 没有“默认就在线跑模型”的路径：默认离线，预算为 0，信任根与租约都要业主显式签发。
- 不代签授权、不绕开额度、不自动购买额度、不推送远端、不做系统级隔离。
- Tier 2 审批只能在真实交互式终端完成；网页、管道、重定向输入都不算审批。
- 本指南只覆盖 MCP 工具面；安装、面板与端口见 `INSTALL_AND_USAGE_zh.md`。