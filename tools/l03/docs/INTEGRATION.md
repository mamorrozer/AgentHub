# L03 统一 MCP 接入说明

## 架构

```text
AgentHub Leader UI
   │  (原有 Controller，不改调度)
   ├── personal/controller/mcp_server.py        ← 任务/计划/分派，仍由 Leader 直接调用
   │
   └── agenthub-tools (L03 网关, stdio)          ← 新增的唯一工具入口
          ├── K06 Browser MCP (stdio)           21 个 browser 工具
          └── K07 Local Bridge MCP (stdio)      15 个只读文件工具
```

网关是**并排的 MCP server**，不是一个新调度器。它不创建任务、不排队、不重试 Controller 的计划，只做三件事：

1. 按能力档案过滤上游工具；
2. 把调用原样转发给 K06 或 K07；
3. 把结果塑形（截断、raw store、审计）。

因此 Leader 仍然是原来的 Leader，Controller 仍然是原来的 Controller；只是把“浏览器”和“文件读取”两个能力从各自的 MCP 换成一个入口。

## 能力档案

| 档案 | 暴露工具 | 数量 |
| --- | --- | --- |
| `browser` | 21 个 K06 工具 + 3 个元工具（启用 file_read 时再加 15） | 39（含文件） |
| `headless` | 20 个 K06 工具（隐藏 `browser_display`）+ 3 个元工具 | 38（含文件） |
| `file_read` | 15 个 K07 工具 + 3 个元工具 | 18（单独） |

`browser` 与 `headless` 同时出现时，`browser` 优先；这是显式规则，避免“超集被静默降级”。

### 文件工具（15）

`list_projects`、`get_server_info`、`list_directory`、`directory_tree`、`read_file`、`read_multiple_files`、`search_files`、`search_content`、`get_file_info`、`get_file_hash`、`index_project`、`list_changes`、`search_index`、`verify_indexed_file`、`get_audit_summary`。

### 浏览器工具（21）

`browser_health`、`browser_open`、`browser_state`、`browser_navigate`、`browser_dom`、`browser_ax`、`browser_screenshot`、`browser_click`、`browser_type`、`browser_press`、`browser_scroll`、`browser_wait`、`browser_tabs`、`browser_download`、`browser_upload`、`browser_pause`、`browser_resume`、`browser_stop`、`browser_close`、`browser_evidence`、`browser_display`。

## 元工具

| 工具 | 用途 | 是否消耗上游 |
| --- | --- | --- |
| `tools_capabilities` | 当前档案、工具名、上游健康、policy revision/项目数 | 轻量探测 |
| `tools_health` | 只返回健康状态和上游延迟 | 是 |
| `tools_fetch_raw` | 按 `rawId` 分页取回被截断的原文 | 否 |

`tools_capabilities` 每次调用都会实时查询 K07 `list_projects`，不缓存授权结果；但它只用于展示，不参与放行。

## 启动顺序

1. Leader 启动时拉起 `mcp/server.mjs`。
2. 网关按 config 拉起 K06（若启用 browser/headless）和 K07（若启用 file_read）。
3. 任一上游启动失败时，网关仍会启动，但对应能力标记为不可用；调用返回 `E_UPSTREAM_UNAVAILABLE`。
4. Leader 先调 `tools_capabilities` 确认档案和 policy revision，再开始任务。

## 输出塑形

默认限制（`config.output`）：

- 单字符串 320 字符；
- 数组 40 项；
- 深度 6；
- 单次响应 24 KB；
- raw store TTL 180 分钟。

超过限制时：

- 结果仍然返回，但被截断的字段标记 `_gateway.truncated = true`；
- 原文写入 `var\raw\<rawId>.json`；- `tools_fetch_raw` 用 `offset` / `limit` 分页取回。

这样 Leader 不会被一个 2 MB 的 `read_file` 或整棵目录树淹没；需要细节时再取。截图默认只返回路径，`inline:true` 才带 base64。

## 审计

网关写 `var\audit\gateway.jsonl`，每次调用一行：

- 工具名、能力、上游、耗时、成功/失败、错误码；
- 只记录路由与结果大小，不落请求参数、文件内容、查询文本或截图字节；
- raw store 的 `rawId` 与调用关联。

K06 和 K07 各自仍有自己的 evidence/audit；网关审计是汇总层，不替代它们。

## 与 Controller 的边界

- Controller 的 18 个工具（`agenthub_project_init`、`create_task`、`dispatch_batch`、`get_status`、`get_artifacts` 等）**不经过网关**，仍由 Leader 直接调用。
- 网关不代理 Controller，也不把 Controller 工具混进 `tools/list`；避免一个入口同时承担“调度”和“执行”。
- 端到端演示里，Controller 和网关是两个独立 stdio 客户端；Leader 侧的顺序是：Controller 建任务 → 网关做浏览器/文件操作 → Controller 查状态。

## 失败处理

| 情况 | 返回 |
| --- | --- |
| 能力未启用 | `E_CAPABILITY_DENIED` |
| 上游未启动 | `E_UPSTREAM_UNAVAILABLE` |
| 上游超时 | `E_UPSTREAM_TIMEOUT` |
| policy 撤销 | `E_PROJECT`（K07 原样） |
| 路径越界 | `E_PATH` / `E_ROOT` |
| reparse/硬链接 | `E_REPARSE` / `E_HARDLINK` |
| 浏览器策略拒绝 | `POLICY_BLOCKED` / `policy blocked` 页面 |

网关不做错误重试、不做错误降级、不把失败包装成空结果。

## 端到端演示的接入方式

`tools\demo.mjs` 同时启动：

1. 真实 Controller（`AgentHub_V1.4.2_Personal`）；
2. L03 网关（`browser + file_read`）；
3. 合成站点（随机 loopback 端口）；
4. 合成工程（复制到 evidence 目录）。

流程：Controller 初始化项目 → 创建 2 步计划 → local worker 完成 → 网关打开表单、提交、截图、触发自动下载 → 读取合成 README、读取 Controller 产物、索引/搜索 → 撤销 policy 再读 → headed 窗口移动副屏。

这不是“单元测试模拟”，是真实 Controller + 真实 Playwright + 真实 K07 进程；唯一被合成的是站点内容和工程文件。
