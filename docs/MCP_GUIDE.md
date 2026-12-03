# AgentHub MCP 工具指南（v0.4.0-preview，V08 审计版）

> 18 个工具；其中 17 个做过真实 stdio JSON-RPC 调用，`reconcile` 只审了 schema（没有构造 `UNCERTAIN` 场景）。本文的“返回值/错误码”均来自实测响应，未实测的会标明。

## 1. 先理解三件事

**1) project 要传绝对路径。**
v0.4.0 的解析规则：绝对路径原样使用；相对名按**程序根**拼接。`agenthub_list_projects` 返回的 `path` 是数据根相对路径（`projects/<name>`），**不能直接回传**。正确做法：

```text
project = AGENTHUB_DATA_DIR + "/" + list_projects.projects[i].path
例：<DATA_ROOT>/projects/demo
```

这是真实 Issue #1（MCP 与面板发现规则不一致），由 U07 修复；本文与补丁只描述现状。

**2) project ≠ workspace。**
- `project` 是**状态目录**：里面必须有 `.agenthub_personal/state.json`。
- `workspace` 只是 `project_init` 的可选参数，用来指定状态目录；它不是“代码仓库”的同义词。
- 对已有仓库直接 `project_init(project=<仓库路径>)` 会把状态写进仓库（实测原 4 个文件变 20 个），并写入 `inputs/goal.md`、`inputs/contract.md`，之后 S03 控制台导入会报 `E_IMPORT_CONFLICT`。推荐顺序：**先导入/复制到数据根，再 init**。

**3) 只读与写操作。**

| 只读（不改状态） | 会改状态 | 会启动进程 |
|---|---|---|
| `list_projects`、`read_project`、`get_status`、`get_artifacts`、`summarize`、`sessions`、`memory_handoff`、`client_capabilities`、`project_locate`、`get_status_batch`、`read_memory`、`get_execution_evidence` | `create_task`、`cancel`、`resume`、`reconcile`、`project_init` | `dispatch_batch`、`resume` |

`project_init` 还会**写文件**（见上）。`cancel` / `reconcile` 具破坏性（`destructiveHint`）。补丁已把这些写进 MCP `annotations`，客户端可据此弹确认。

## 2. 连接配置

项目级 `.mcp.json`（Claude Code；DeepSeek 可用同形状，未端到端验证）：

```json
{
  "mcpServers": {
    "agenthub-controller": {
      "type": "stdio",
      "command": "D:\\AgentHub\\app\\.venv\\Scripts\\python.exe",
      "args": ["-u", "D:\\AgentHub\\app\\personal\\controller\\mcp_server.py"],
      "env": {
        "PYTHONPATH": "D:\\AgentHub\\app",
        "PYTHONUTF8": "1",
        "AGENTHUB_DATA_DIR": "D:\\AgentHub\\data"
      }
    }
  }
}
```

生成命令（推荐，不要手写）：

```powershell
$env:AGENTHUB_DATA_DIR = "<DATA_ROOT>"
.\.venv\Scripts\python.exe -m agenthub_n03 mcp generate --client claude-code --project-dir "<DATA_ROOT>\projects\demo"
```

| 客户端 | v0.4.0 状态 | 说明 |
|---|---|---|
| Claude Code | 支持项目级 `.mcp.json` | 已有文件需 `--merge` |
| DeepSeek（Claude Code host） | 复用 Claude Code 格式 | 未做端到端认证验证 |
| Codex | 输出 TOML 片段 | 需手工合并到 `CODEX_HOME`，向导不改全局配置 |
| OpenCode | 生成 `opencode.json` | 项目级；未端到端验证 |
| 豆包 | 只能安装/探测，项目级 MCP 格式未验证 | 不要声称已接通 |
| WorkBuddy | **未验证项目级格式**（`NO_VERIFIED_PROJECT_MCP_FORMAT_FOR_THIS_CLIENT`） | 只能把上面的 stdio JSON 交给客户端“自定义 MCP”入口，属于人工配置 |
| Local | 内置确定性执行器 | 没有 `code` 能力，不能声明 `implement` |

## 3. 工具参考

格式：`名称` — 作用；关键参数；返回；常见错误。全部参数名与类型与 `tools/list` 一致。

### 3.1 项目发现

**`agenthub_list_projects`**（只读）
无参数。返回 `{schema, projects[], total}`；每项含 `path`（数据根相对）、`display_name`、`goal`、`counts{total,completed,running,pending,failed,cancelled,uncertain}`、`registered`。空数据根返回 `projects: []`，不报错。

**`agenthub_project_locate`**（只读）
`query`：名称片段 / 目标关键词 / `projects/<name>`。返回 `{count, projects[]}`。传绝对路径返回 0（已知限制）。

**`agenthub_read_project`**（只读）
`project`（必填）、`with_handoff`（bool，默认 false）。
返回 `{ok, project, goal, counts, budget}` + 可选 handoff。
未初始化：`isError=true`，`{ok:false, status:"NOT_INITIALIZED", project, hint, next_action}`（补丁新增 `next_action`）。

**`agenthub_get_status_batch`**（只读）
`projects[]`（必填）、`brief`（默认 true）。返回 `{projects:[{project, ok, running, counts}], total}`；单个工程缺失只影响该条。

**`agenthub_project_init`**（写文件）
`project`（可选，省略则按 goal 生成目录）、`goal`（必填）、`workspace`（可选）。
返回 `{ok, already_initialized, project}`。副作用：`.agenthub_personal/*`、`.agents/mcp_config.json`、`.mcp.json`、`inputs/goal.md`、`inputs/contract.md`、`results/`、`runs/`，并生成默认 6 步 Local 计划。

### 3.2 任务与调度

**`agenthub_create_task`**（写状态）
`project`（必填）、`goal`、`specs[]`、`mode`（fast/balanced/deep）、`constraints[]`、`replace`、`auto_assign`。
`specs` 每项：`{step_id,title,role,agent,depends_on[],expected_artifacts[],prompt?,timeout_seconds?}`。
- 只给 `goal` 时 **默认 replace=true**：会替换已有步骤。
- `agent=local` 只能配 `requirements|tests|verify|review|summarize` 等无代码角色；声明 `implement` 会得到 `CAPABILITY_MISSING: local cannot satisfy code`。
成功时返回 `{ok:true, …}` 并回写计划；失败走统一错误 envelope（见第 4 节）。
常见错误：`PROJECT_NOT_AUTHORIZED`（工程未写进 `.agenthub_personal/worker_policy.json`）、`PROJECT_NOT_INITIALIZED`、`CAPABILITY_MISSING`。

**`agenthub_dispatch_batch`**（启动进程）
`project` 或 `projects[]`（二选一）、`step_ids[]`、`wait`、`timeout`、`max_concurrent_projects`。
- 单工程 `wait` 默认 **true**；多工程默认 **false**；`timeout` 默认 120 秒。
- `wait=true` 时返回 `{ok, project, run_id, finished, status{COMPLETED,...}, summary{all_completed, artifacts_verified, telemetry}}`。
- 超时不会杀进程，用 `get_status` 继续轮询。
常见错误：`INVALID_ARGUMENT`（两个工程参数都没给）、`PROJECT_NOT_INITIALIZED`。

**`agenthub_cancel`**（破坏性）
`project`、`grace`（秒，默认 10）。返回 `{ok, killed_process, running, counts}`。运行中的步骤变 `UNCERTAIN`，永不自动重放。

**`agenthub_resume`**（启动进程）
`project`、`reopen_cancelled`（默认 true）、`wait`（默认 false）。
**注意**：对已完成工程调用也会起一个“空跑”run（无 ready 步骤，`running=false`），返回 `run_id`。不是错误，但会多一条 run 记录。

**`agenthub_reconcile`**（写状态）
`project`、`step_id`、`reason`（必填）、`by`。给 `UNCERTAIN` 步骤留下人工结论，之后才能 resume。

### 3.3 产物与证据

**`agenthub_get_artifacts`**（只读）
`project`、`step_id`、`include_content`、`max_chars`（默认 800）。返回 `{ok, artifacts:[{path,sha256,verified,content?}], counts}`。二进制跳过预览。

**`agenthub_get_execution_evidence`**（只读）
`project`、`step_id`、`attempt`（**1 起**，必填）、`kind`（`summary|stdout|stderr|codex_message`，默认 summary）、`max_chars`（默认 800）。
返回 `{ok, step_id, attempt, record{status, reason_code, artifacts[], evidence_ref, launch_fact, outcome_fact}}`；`kind=stdout` 返回带 `sha256` 的有界文本。
`attempt=0` 或 step 不存在：`{ok:false, error:"execution evidence not found"}`。
补丁前对 Local 恒为 not found（证据根硬编码 + 隔离 work 目录过滤）；补丁后正常。

**`agenthub_summarize`**（只读）
`project`。返回 `{ok, counts, all_completed, failed[], uncertain[], artifacts_verified, artifacts_total, telemetry{model_requests, local_launches, total_duration_seconds, tokens}, agent_stats}`。`tokens` 在客户端不报用量时为 `UNKNOWN`，不是 0。

**`agenthub_sessions`**（只读）
`project`。返回各客户端的 resume 索引。

**`agenthub_memory_handoff`**（只读）
`project`、`step_id`（必填）、`max_chars`（默认 2400）。返回 `{ok, schema, task_id, files[], memory, ...}`。

**`agenthub_read_memory`**（只读）
`project`、`query`（子串，可空=最近记录）、`limit`（默认 20）。实测 `query="goal"` 返回 0 条（记忆记录文本里没有这个词），属正常过滤结果。

### 3.4 客户端能力

**`agenthub_client_capabilities`**（只读，无网络调用）
`include_models`（bool）。
返回 `{schema, clients[], models?, policy}`。`available: true` **不等于**已认证/有预算；在线派发还需 policy 开启、模型已验证、订阅或预算预留。

## 4. 错误语义速查

| 现象 | 码 | 含义 / 处理 |
|---|---|---|
| `ok:false, status:NOT_INITIALIZED` | `NOT_INITIALIZED` | 路径下没有 `state.json`；响应里的 `project` 字段显示服务端实际解析到的路径 |
| 短名/相对路径找不到工程 | `NOT_INITIALIZED` | 短名被拼到程序根；改传绝对路径 |
| 创建任务被拒 | `PROJECT_NOT_AUTHORIZED` | 工程未写入 `.agenthub_personal/worker_policy.json` |
| 声明 local 做 implement | `CAPABILITY_MISSING` | Local 无 code 能力；改用 init 自带计划或在线客户端 |
| 缺参数 | `MISSING_ARGUMENT` | 按提示补 `project`/`step_id` 等 |
| 未知工具 | `UNKNOWN_TOOL` | 工具名拼错；对照本文 |
| 工具内部异常 | `CONTROLLER_ERROR` | 通常是路径/权限/状态问题，`message` 带异常类名 |
| 网页审批被拒 | `MANUAL_CLI_REQUIRED`（HTTP 410） | 审批只能在真实终端 CLI 完成 |
| 无会话访问 API | `SESSION_REQUIRED`（HTTP 401） | 先 `GET /` 拿 cookie；写操作还需 `/api/l05/bootstrap` 里的 `data.security.state_token` 作 `X-L05-Token` |

## 5. 明确不在本版本

- `agenthub` 没有“运行在线模型”的默认路径：预算 0、Worker 全关、审批需本机 CLI。
- 没有项目级 WorkBuddy 格式，也没有“自动发现所有已有工程”的 MCP 工具（`list_projects` 只看数据根 `projects/`）。
- `agenthub_get_execution_evidence` 只读本地证据，不返回完整日志；完整 stdout 需 `kind=stdout` 且受 `max_chars` 限制。
- 没有 MCP 写接口可以改授权/预算；这些必须走 `agenthub_projects approve` 或 `agenthub-admin.cmd`。
