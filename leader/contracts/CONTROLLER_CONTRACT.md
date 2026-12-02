# Controller MCP 可复用工具调用契约

机器可读契约见 [`controller_mcp_contract.json`](controller_mcp_contract.json)，覆盖当前 `agenthub-controller` 全部 **18 个真实工具**（TASK43 核心 13 个 + TASK45 扩展 5 个）。

## 1. 最小上下文默认参数（必须显式传）

| 工具 | 最小参数 | 原因 |
|---|---|---|
| `agenthub_client_capabilities` | `{"include_models": false}` | 避免多余模型列表，只拿健康与可用标志 |
| `agenthub_read_project` | `{"project": P, "with_handoff": false}` | 仅交接/续做时再开 `with_handoff=true` |
| `agenthub_read_memory` | `{"project": P, "query": Q, "limit": 5}` | 有界召回，不读全量历史 |
| `agenthub_create_task` | `{"project": P, "specs": [...], "replace": true}` | 已有计划直传 `specs`，不触发规划模型 |
| `agenthub_dispatch_batch` | `{"project": P, "wait": true, "timeout": T}` | 服务端等待一次返回，避免多轮空轮询 |
| `agenthub_get_status` | `{"project": P, "brief": true}` | TASK43 默认 `brief=false`；必须显式传 `true` |
| `agenthub_get_status_batch` | `{"projects": [...], "brief": true}` | 批量短状态（最多 50 个项目） |
| `agenthub_get_artifacts` | `{"project": P, "include_content": false}` | 默认只查路径 + `exists` + SHA-256 `verified` |
| `agenthub_get_execution_evidence` | `{"project": P, "step_id": S, "attempt": N, "kind": "summary", "max_chars": 2000}` | **仅失败/对账时调用**；先 `summary`，必要时再查 `stderr`/`stdout`/`codex_message` |

## 2. 状态判读契约

- `COMPLETED`：仅当 `expected_artifacts` 全部 `exists=true` 且 `verified=true` 才算完成。
- `FAILED` / `BLOCKED`：读取 `agenthub_get_execution_evidence(kind="summary")` 定位 `reason_code`；常规修复由 TASK42 最多执行 2 轮，不盲目重跑。
- `UNCERTAIN`：绝对禁止自动重放或切换 Worker；先查证据、产物哈希与 `agenthub_sessions`，确认后调用 `agenthub_reconcile` 再 `agenthub_resume`。
- `UNKNOWN`：未上报用量或未知状态保持原样 `UNKNOWN`，禁止由字符数反推或编造。

## 3. 会话复用与防递归契约

- 续做前先调 `agenthub_sessions(project)`：若 `can_auto_resume=true` 且无 `requires_manual_reconcile`，优先复用已有会话（`agenthub_resume` 或 `antigravity --conversation <id>`）。
- 通过 `agenthub_memory_handoff(project, step_id, max_chars=2400)` 下发的 Worker 契约固定携带 `planning_depth=1`、`allow_sub_planning=false`，严禁 Worker 再次创建 Leader 或调用 `agenthub_create_task`。
