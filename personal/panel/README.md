# AgentHub V1.2 个人版 · 用户操作面板

一个用 Python 标准库实现的本机 Web 面板。V1.2 在 V1.1 框架上**增量**加入：工作区项目选择、任意任务与依赖、按 step_id 实时输出、人工交接、可命名工作流。

**不重做界面框架，不新建另一套面板。面板不另造状态源**：任务状态永远以主线 CLI / `.agenthub_personal/state.json` 为准。新增的任务写入也只通过 `import personal.core` 调用 `load_state / save_state / append_event`，不修改 `core.py`。

## 启动

在统一工作区 `<workspace>` 下执行：

```bat
python -B -X utf8 personal/panel/server.py
```

也可通过主线 CLI 启动（效果相同，仍然只绑定回环地址）：

```bat
python -B -X utf8 personal/cli.py panel --host 127.0.0.1 --port 8765
```

浏览器访问 <http://127.0.0.1:8765/>。

可选参数：

```bat
python -B -X utf8 personal/panel/server.py --port 8765 --project "demo/v1_demo"
```

- `--port`：默认 `8765`。
- `--project`：默认项目路径（工作区内相对路径或绝对路径）；也可用页面输入框、环境变量 `AGENTHUB_PROJECT` 覆盖；均未设置时自动取 `demo/` 下首个已初始化项目。

停止：终端按 `Ctrl+C`。

## 安全边界

- **只绑定 `127.0.0.1`**，不提供修改监听地址的选项。
- 不执行 shell；所有 CLI 调用使用 `subprocess.run([...])` 参数列表。
- 静态文件服务限制在 `panel/` 目录内，防止目录穿越。
- 不读凭据/令牌/Cookie/API Key，不调用 Codex，不发模型测试请求，不购买额度，不重放失败请求，不改系统环境/PATH/注册表/服务/ACL。
- 工作区项目列举只覆盖工作区白名单（可用环境变量 `AGENTHUB_PANEL_PROJECT_ROOTS` 以 `os.pathsep` 追加根目录）；**不提供任意系统盘浏览**。手工输入绝对路径仍可用，但会标注 `in_workspace=false`，列举不覆盖它。
- 产物路径必须是工作区内相对路径，拒绝绝对路径、盘符与 `..`。
- 工作流保存在 `personal/panel/workflows/`；工作区内项目路径以相对路径保存，工作区外的手工路径保留绝对路径。

## UI 使用流程

1. **项目配置**：点「列举」查看工作区候选工程，或直接填绝对路径 → 点「校验」规范化路径并显示是否在工作区/是否已初始化 → 填总体目标。
2. **能力核对**：页面「Agent 选择」下方表格来自 `personal/clients/CAPABILITY_MATRIX.json`，显示真实状态、模型来源与额度。只有 `local`/`doubao`/`antigravity` 可选；`opencode`（QUOTA_BLOCKED）、`workbuddy`（MANUAL_REQUIRED）、`codex`（DISABLED）默认不可选。
3. **自定义任务**：在第 2 区填写 `step_id / 标题 / agent / role / task_type / model / expected_artifacts / depends_on`，点「加入草稿」；可编辑、删除。点「保存任务列表到 state」才写入主线 `state.json`；「从 state 载入」重新读取。依赖环与非法产物路径会被拒绝。`role` 决定本地 worker 行为；`task_type` 是任务分类。
4. **执行**：点「开始执行」→ 主线 `core.dispatch` 遍历 `state["steps"]` 真实执行，面板不伪造结果。注意「生成默认计划」会重建 V1.1 的 6 步并覆盖自定义任务，页面会二次确认。
5. **实时输出**：第 4 区选 `step_id`，显示该步状态、`reason_code`、开始时间、结束时间、耗时、attempt、run_id、产物（path/sha256/verified）及按步骤过滤的事件日志；每 5 秒随自动刷新更新。
6. **控制**：暂停 / 恢复 / 取消（对应主线 `control stop`）。取消后状态按主线真实值显示 `CANCELLED` / `STOP_REQUESTED` / `UNCERTAIN`，不覆盖成 `NOT_STARTED`；只有 `UNCERTAIN` 步骤可通过「人工交接」填写 `by`/`reason` 走 `reconcile`。
7. **审查**：审查必须提供真实证据文件，主线强制校验证据结论与产物哈希绑定，没有自动 ACCEPTED 路径。
8. **工作流**：填写名称 → 「保存当前配置」（项目路径、目标、Agent、模型、任务类型、任务列表与依赖）→ 列表「载入」或「删除」。

## API 契约

所有 `/api/*` 返回 JSON。V1.1 的 4 个 API 完全保持原样（返回壳字段 `ok/degraded/error/command/returncode/stdout/stderr/data`）：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/status[?project=...]` | 主线 CLI `status --json` |
| GET | `/api/logs[?project=...&step=STEP-01]` | 主线 CLI `logs --step ... --json` |
| GET | `/api/artifacts[?project=...&step=STEP-01]` | 主线 CLI `artifacts --step ... --json` |
| POST | `/api/action` | 见下方 action 列表 |

V1.1 `action` 仍为 `project-init / plan / run / pause / resume / stop / review`；V1.2 新增 `reconcile`（人工交接，仅 UNCERTAIN 步骤有效）：

```json
{ "project": "demo/v1_demo", "action": "reconcile", "step": "STEP-02", "by": "operator", "reason": "UNKNOWN 结果人工确认" }
```

V1.2 新增 API 统一返回壳：`{ "ok": true, "error": null, "data": {...} }`；失败为 `{"ok": false, "error": "...", "data": {}}`（HTTP 200，便于前端统一提示）。

| 方法 | 路径 | data 字段 |
| --- | --- | --- |
| GET | `/api/projects` | `roots`, `projects[{path, display, name, initialized, in_workspace}]`, `note` |
| GET | `/api/project/validate?path=...` | `ok, exists, in_workspace, initialized, path, display, reason, note` |
| GET | `/api/capabilities` | `agents[{agent, selectable, real_status, status_source, model, model_source, quota, quota_source, version, installed, block_reason, evidence, note}]`, `task_types`, `roles`, `defaults` |
| GET | `/api/tasks?project=...` | `project, display, updated_at, goal, config, control, review_status, tasks[], task_types, roles, agents, note` |
| POST | `/api/tasks` | body `{project, action, tasks|task|step_id}`，返回 `{action, detail, task_count, tasks}` |
| GET | `/api/workflows` | `dir`, `workflows[{name, saved_at, project, project_display, task_count}]` |
| POST | `/api/workflows` | body `{action, name, config}`；action = `list/save/load/delete` |

`tasks[]` 单项字段（缺失值一律返回 `UNKNOWN`，不推断）：

```json
{
  "step_id": "CUSTOM-01", "title": "编写需求", "agent": "local", "role": "requirements",
  "task_type": "requirements", "model": "UNKNOWN",
  "expected_artifacts": ["inputs/requirements.json"], "depends_on": [],
  "status": "PENDING", "reason_code": "UNKNOWN", "attempt": 0, "run_id": "UNKNOWN",
  "started_at": "UNKNOWN", "finished_at": "UNKNOWN", "elapsed_seconds": "UNKNOWN",
  "artifacts": [{"path": "src/calc.py", "sha256": "...", "bytes": 123, "verified": true, "missing": false}]
}
```

`/api/tasks` 的 `action`：

- `set-list`：用 `tasks` 数组整体替换 `state["steps"]`（保留相同 `step_id` 的运行时字段）。
- `add`：新增一个任务；`update`：按 `step_id` 更新；`delete`：删除并清理其他任务的依赖。
- `reset`：**显式**把所有任务置为 `PENDING` 并清空运行字段；不会自动调用，也不会把取消状态悄悄改成 `NOT_STARTED`。

## 可复现 curl（不启动真实模型）

先启动服务：`python -B -X utf8 personal/panel/server.py --port 8765`。

```bash
# 能力证据 / 项目列举 / 路径校验
curl "http://127.0.0.1:8765/api/capabilities"
curl "http://127.0.0.1:8765/api/projects"
curl "http://127.0.0.1:8765/api/project/validate?path=demo/v1_demo"

# 读取任务（真实 state.json 视图）
curl "http://127.0.0.1:8765/api/tasks?project=demo/v1_demo"

# 写入自定义任务（只改 state.steps，不执行模型）
curl -X POST "http://127.0.0.1:8765/api/tasks" -H "Content-Type: application/json" \
  -d '{"project":"demo/v1_demo","action":"set-list","tasks":[{"step_id":"CUSTOM-01","title":"编写需求","agent":"local","role":"requirements","task_type":"requirements","model":"UNKNOWN","expected_artifacts":["inputs/requirements.json"],"depends_on":[]},{"step_id":"CUSTOM-02","title":"实现模块","agent":"doubao","role":"implement","task_type":"implement","model":"seed-lite-7b","expected_artifacts":["src/calc.py"],"depends_on":["CUSTOM-01"]}]}'

# 工作流保存 / 列出 / 载入 / 删除
curl -X POST "http://127.0.0.1:8765/api/workflows" -H "Content-Type: application/json" \
  -d '{"action":"save","name":"my_flow","config":{"project":"demo/v1_demo","goal":"示例目标","agents":"local,doubao","parallel":"2","timeout":"120","budget":"4","model":"UNKNOWN","default_task_type":"implement","tasks":[]}}'
curl "http://127.0.0.1:8765/api/workflows"
curl -X POST "http://127.0.0.1:8765/api/workflows" -H "Content-Type: application/json" \
  -d '{"action":"load","name":"my_flow"}'
curl -X POST "http://127.0.0.1:8765/api/workflows" -H "Content-Type: application/json" \
  -d '{"action":"delete","name":"my_flow"}'

# 人工交接（仅 UNCERTAIN 步骤会成功；这里演示契约）
curl -X POST "http://127.0.0.1:8765/api/action" -H "Content-Type: application/json" \
  -d '{"project":"demo/v1_demo","action":"reconcile","step":"STEP-02","by":"operator","reason":"人工确认 UNKNOWN 结果"}'
```

## 测试

```bat
python -B -X utf8 personal/panel/test_panel.py
python -B -X utf8 personal/panel/test_panel_v12.py
node --check personal/panel/app.js
python -m py_compile personal/panel/server.py personal/panel/task_store.py personal/panel/test_panel_v12.py
```

- V1.1 自检：9 项全绿，证据 `evidence/test_results.json`。
- V1.2 离线自检：19 项全绿，证据 `evidence/test_results_v12.json`；不启动模型、不调用 Codex、不发送测试请求，临时工程在测试结束后自动清理。

## 诚实边界（哪些字段是 UNKNOWN，哪些能力仍未实现）

**UNKNOWN 字段**

- `model`：默认 `UNKNOWN`。目前只有豆包在证据 `CAPABILITY_MATRIX.json → clients[].real_request_result.model` 中有真实值 `seed-lite-7b`；其他 agent 一律 `UNKNOWN`。
- `quota` / `quota_source`：证据中没有数值额度字段，全部 `UNKNOWN`。OpenCode 只显示状态 `QUOTA_BLOCKED`，不编造剩余额度。
- `started_at` / `finished_at` / `elapsed_seconds`：主线 `state.json` 未写入时显示 `UNKNOWN`，不从事件日志猜测。
- 产物 `sha256`：主线未记录时 `UNKNOWN`；`verified=true` 仅在有 sha256 且 `missing=false` 时成立（该 sha256 由主线对真实文件计算）。
- `reason_code` / `run_id` / `version`：无真实值时 `UNKNOWN`。

**能力边界**

- `antigravity`：标签为 `NO_SESSION_CONTEXT`（`PENDING_TASK33`，未注册为 integrated）。UI 可选以表达用户意图，但**不宣称可用**；主线执行会因无会话上下文返回 `BLOCKED`/`BRIDGE_ERROR`，面板如实显示。
- `codex`：`DISABLED`，面板不调用、不探测。
- `opencode`：`QUOTA_BLOCKED`，默认不可选；不发测试请求、不购买、不重放。
- `workbuddy`：`MANUAL_REQUIRED`（ACP_INITIALIZE_UNPROVEN），默认不可选，只做人工交接说明。
- 本地 worker 只实现 `requirements / implement / tests / verify / review / summarize` 六个固定角色与固定产物路径（如 `src/calc.py`、`tests/test_calc.py`）。自定义任务若用 local 且 `expected_artifacts` 不匹配，会得到 `ARTIFACT_MISSING`；非 local 的真实产物需由真实模型 client 生成并经主线校验。**面板绝不伪造执行结果或产物。**
- 未实现：模型请求/额度探测（面板只读取已有证据）、逐行流式 stdout（只展示事件日志）、Antigravity 会话注册、Codex 接入、自动重试/自动重放、分布式调度、用户认证。
- 「生成默认计划」会重建 V1.1 六步计划并覆盖自定义任务；这是主线 `plan_configure` 的既有语义，UI 已给出确认提示。
- 取消后 `CANCELLED`/`UNCERTAIN` 是主线真实值；面板不自动把它改成 `NOT_STARTED`，也不会在刷新时覆盖。`reset` 只有用户显式点击才会执行。
