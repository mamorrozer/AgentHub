# K06 — AgentHub Browser Workspace

独立浏览器工作区：让 AgentHub 的 AI 在**自己的 Chromium 上下文**里操作网页，不接管用户日常 Chrome/Edge，不读取其 Cookie、历史、密码和登录状态。

- 工作区：`<bundle>\tools\browser`
- 运行时：Node.js 22 + `playwright-core@1.64.0` + 已缓存的 Chromium 1248
- 接口：MCP stdio（21 个 `browser_*` 工具）+ 可直接 import 的 `BrowserWorkspace`
- 测试：`node:test`，本地合成站点，全部离线
- 未使用任何在线模型；模型成本 0

## 快速开始

```powershell
cd <bundle>\tools\browser
npm install                    # 仅 playwright-core，浏览器使用本机 ms-playwright 缓存
node demo\run_demo.mjs         # 离线演示（headless），约 15 秒
node demo\run_demo.mjs --headed  # 可见浏览器演示
npm test                       # 适配器 + MCP 集成测试
```

演示输出：`var\demo\run-<时间戳>\demo-report.md` 与 `var\demo\run-<时间戳>\evidence\demo-main\`。

## MCP 接入

下面是**模板**，不是可直接使用的配置：`<AGENTHUB_ROOT>` / `<DATA_ROOT>` / `<NODE_EXE>`
是占位符，MCP 客户端不会替你展开。

```json
{
  "mcpServers": {
    "agenthub-browser": {
      "command": "<NODE_EXE>",
      "args": ["<AGENTHUB_ROOT>/tools/browser/mcp/server.mjs"],
      "env": {
        "AGENTHUB_BROWSER_HOME": "<DATA_ROOT>/browser",
        "AGENTHUB_BROWSER_HEADLESS": "1",
        "AGENTHUB_BROWSER_NETWORK_POLICY": "sensitive_blocklist"
      }
    }
  }
}
```

在程序根执行下面这条命令，会把模板渲染成本机绝对路径并写到 `<数据根>\rendered\`
（程序根保持只读，升级不会删掉你的客户端配置）：

```powershell
.\.venv\Scripts\python.exe scripts\render_client_configs.py --write
```

`AGENTHUB_BROWSER_HOME` 必须指向数据根，不能指向程序根内部：升级会替换程序根，证据会跟着丢。

手动调试：`node mcp\server.mjs`（换行分隔 JSON-RPC 2.0，stdout 只输出协议消息）。

## 典型工作流

1. `browser_open` 建任务（可带 `url`、`headless`、`profile`、`dialogPolicy`）。
2. `browser_dom` 拿结构化元素（`ref`、角色、名称、值、可见性、坐标），必要时 `includeOutline:true`。
3. 用 `ref` 执行 `browser_click` / `browser_type` / `browser_scroll`。
4. `browser_wait` 等元素/文本/URL/网络空闲；`browser_screenshot` 作为视觉补充。
5. `browser_evidence` 取证据；`browser_stop` / `browser_close` 收尾。

结构化 DOM 优先，截图识别只作补充；每个任务独立 `BrowserContext`（或显式 `profile` 的独立持久化目录）。

## 工具清单

| 分组 | 工具 |
|------|------|
| 生命周期 | `browser_health` `browser_open` `browser_state` `browser_pause` `browser_resume` `browser_stop` `browser_close` |
| 页面 | `browser_navigate` `browser_dom` `browser_ax` `browser_screenshot` `browser_wait` `browser_scroll` |
| 交互 | `browser_click` `browser_type` `browser_press` |
| 标签页 | `browser_tabs`（list/new/switch/close） |
| 文件 | `browser_download` `browser_upload` |
| 证据与显示 | `browser_evidence` `browser_display` |

完整 JSON Schema 在 `mcp/tools.mjs`；调用示例见 `demo/run_demo.mjs`。

## 明确边界

- 只启动自己拉起的 Chromium（Playwright 临时 profile），**不 attach** 到用户日常浏览器。
- 默认 `sensitive_blocklist`：拦截银行/支付/赌博/赛事等主机；测试与演示使用 `local_only`。
- 不访问真实比赛、金融、支付网站；不启动在线模型。
- 下载只能落到 `AGENTHUB_BROWSER_DOWNLOAD_ROOT`；上传只接受 `AGENTHUB_BROWSER_UPLOAD_ROOTS` 内的文件，含路径穿越与符号链接检查。
- 截图、DOM、事件都落在任务证据目录，不删除历史证据。

## 目录

```
src/        config / policy / errors / evidence / dom / session / adapter / mcp-client
mcp/        server.mjs（stdio JSON-RPC）+ tools.mjs（Schema）+ 接入配置模板
fixtures/   本地合成站点（表单、动态、弹窗、下载、上传、异常恢复、标签页、滚动）
tests/      adapter.test.mjs（15 项）+ mcp.test.mjs（2 项）
demo/       离线端到端演示（走真实 MCP 接口）
docs/       合并接口、副屏显示预留说明
var/        运行时证据、下载、上传、profile（可清理）
```

## 配置

| 环境变量 | 默认 | 说明 |
|----------|------|------|
| `AGENTHUB_BROWSER_HOME` | `<项目>\var` | 证据/下载/上传/profile 根目录 |
| `AGENTHUB_BROWSER_DOWNLOAD_ROOT` | `<home>\downloads` | 下载授权根 |
| `AGENTHUB_BROWSER_UPLOAD_ROOTS` | `<home>\uploads` | 上传授权根，`;` 分隔 |
| `AGENTHUB_BROWSER_HEADLESS` | `1` | 默认无头 |
| `AGENTHUB_BROWSER_NETWORK_POLICY` | `sensitive_blocklist` | `sensitive_blocklist` / `local_only` / `allow_all` |
| `AGENTHUB_BROWSER_ALLOWED_HOSTS` | 空 | 额外放行主机，`;` 分隔 |
| `AGENTHUB_BROWSER_MAX_TASKS` | `4` | 并发任务上限 |
| `AGENTHUB_BROWSER_OP_TIMEOUT_MS` | `15000` | 单操作超时 |
| `AGENTHUB_BROWSER_NAV_TIMEOUT_MS` | `30000` | 导航超时 |
| `AGENTHUB_BROWSER_SECONDARY_BOUNDS` | 空 | 副屏窗口坐标 `x,y,w,h` |
| `AGENTHUB_BROWSER_PROFILE_MODE` | `context` | `context` / `persistent`（单任务仍可用 `profile` 参数显式持久化） |

## 证据结构

```
var/evidence/<taskId>/
  meta.json
  events.jsonl       # 每个操作、导航、弹窗、下载、策略拦截
  summary.json       # 停止时生成：计数、动作列表、起止时间
  screenshots/*.png
```

`browser_evidence` 返回文件清单、计数与可选事件尾部。

## 已知限制

- 不支持把窗口嵌入 AgentHub Desktop 的自绘面板；当前只提供窗口边界查询/移动（副屏预留）。
- Playwright 版本锁定 1.64.0，以匹配本机 `ms-playwright\chromium-1248`；换机器需 `npx playwright install chromium`。
- 无浏览器级代理池、无验证码识别、无真实账号登录流程（按任务边界不做）。
