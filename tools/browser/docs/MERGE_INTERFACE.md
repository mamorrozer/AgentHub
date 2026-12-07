# 合并接口（K06 → AgentHub 主线）

本工作区独立运行，不修改 G5/J05 首发工作区、旧发行版或共享源码。合入方式只有三类，均为增量。

## 1. MCP 工具（首选）

启动：

```
node <bundle>\tools\browser\mcp\server.mjs
```

协议：MCP stdio，换行分隔 JSON-RPC 2.0；仅实现 `initialize`、`ping`、`tools/list`、`tools/call`、`shutdown`。

AgentHub Controller / Panel 只需把 `browser_*` 工具当作普通 MCP 工具注册。建议动作映射：

| AgentHub 动作 | MCP 工具 |
|---------------|----------|
| 打开浏览器任务 | `browser_open`（可带 `taskId`、`url`、`headless`、`profile`） |
| 读取页面结构 | `browser_dom`（首选）/ `browser_ax` |
| 点击/输入/按键 | `browser_click` / `browser_type` / `browser_press` |
| 等待 | `browser_wait`（element/text/url/network_idle/load/sleep） |
| 视觉补充 | `browser_screenshot`（`inline:true` 返回 image content） |
| 标签页 | `browser_tabs` |
| 文件 | `browser_download` / `browser_upload` |
| 暂停/停止 | `browser_pause` / `browser_resume` / `browser_stop` / `browser_close` |
| 证据 | `browser_evidence` |
| 副屏 | `browser_display` |

每个结果都是 `{ ok:true, taskId, durationMs, ... }`；失败为 `{ ok:false, error:{ code, message, retriable, hint, details } }`，MCP 层同时置 `isError:true`。错误码稳定：`TIMEOUT`、`NETWORK`、`POLICY_BLOCKED`、`PATH_NOT_AUTHORIZED`、`STALE_REF`、`PAUSED`、`STOPPED`、`TASK_NOT_FOUND` 等。

## 2. 进程内调用（可选）

```js
import { BrowserWorkspace, loadConfig } from '<AGENTHUB_ROOT>/tools/browser/src/adapter.mjs';
const ws = new BrowserWorkspace(loadConfig({ home: '<DATA_ROOT>/browser' }));
const t = ws.getTask((await ws.open({ url })).taskId);
await t.dom({ maxNodes: 300 });
```

`src/mcp-client.mjs` 提供即用型 stdio 客户端（`McpClient`），Panel 可以直接嵌入而不必自己实现 JSON-RPC。

## 3. 证据/事件契约

- 目录：`<AGENTHUB_BROWSER_HOME>\evidence\<taskId>\`
- `events.jsonl`：`ts/type/taskId` 固定字段；`operation` 事件含 `op/status/durationMs/summary`；下载含 `path/bytes/sha256`。
- `summary.json`：任务停止时生成，含 `counters`（ops/failures/screenshots/downloads/uploads/dialogs/policyBlocks/retries）与 `actions`。
- Panel 可直接读 JSON 文件，无需数据库迁移。

## 4. 不修改共享文件的承诺

- 新增代码全部位于 `<bundle>\tools\browser`。
- 不新增/修改 `<AGENTHUB_LAB>\next_features` 或首发 worktree 的任何文件。
- 若主线要内置，只需拷贝 `src/`、`mcp/` 与 `package.json` 的 `playwright-core` 依赖，并按需挂一个工具分组。
- 不 push、不建 Release。

## 5. 与既有成果的关系

- 复用 AgentHub 现有 MCP 传输约定（stdio）与结构化错误习惯。
- 未复制既有 Controller/Worker/SQLite 预算模块；浏览器能力作为独立适配器，由 Controller 调度。
- 参考源码基线（只读）：
  - `<AGENTHUB_LAB>\v142_rc12_parallel\integration\final_worktree`
  - `<AGENTHUB_LAB>\preview_release`
  - `<bundle>\tools\local_bridge`

基线哈希由统一基线管理者记录；本工作区不声称与上述工作树同一版本。
