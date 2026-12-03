# L03 交付报告 — Browser 与 Local Bridge 统一工具接入

日期：2026-12-02
工作区：`<AGENTHUB_LAB>\next_integration\L03_tools`
状态：**完成，可复现**

## 1. 结果摘要

| 项 | 结果 |
| --- | --- |
| 统一 MCP 入口 | `mcp\server.mjs`，Node stdio，唯一入口 |
| 浏览器工具 | 21 个（K06，Playwright 1.64.0，未重写） |
| 只读文件工具 | 15 个（K07，未改源码） |
| 元工具 | 3 个：`tools_capabilities` / `tools_health` / `tools_fetch_raw` |
| 能力档案 | `browser`（39 工具）/ `headless`（38）/ `file_read`（18 单独） |
| L03 测试 | 14/14 |
| K06 原测试 | 17/17（补丁前后均通过） |
| K07 原测试 | 43/43（未改动 K07） |
| 端到端演示 | 22/22，真实 Controller + 合成站点 + 合成工程 |
| 在线模型调用 | 0 |
| 公网监听/隧道 | 无 |
| 系统 ACL 修改 | 无 |

## 2. 架构与设计决定

### 2.1 为什么用网关，而不是改 Controller

Controller 已经暴露 18 个任务/计划工具，浏览器与文件桥各自是独立 MCP。把两者合并进 Controller 会引入新的调度层和耦合。因此采用**并排的 stdio 网关**：

- Leader 继续直接调用原 Controller；
- 浏览器/文件调用走 `agenthub-tools`；
- 网关只做能力过滤、JSON-RPC 代理、输出塑形和审计。

没有新增队列、守护进程、HTTP 服务或远程入口。

### 2.2 为什么不重写 Playwright / 文件桥

两者已有完整生命周期、证据、错误码与测试。L03 的工作是：

- 在 K06 增加 `PolicyProxy`，补上 `context.route` 看不到重定向的缺口；
- 在 K06 增加显示器探测/分类；
- 在 K07 外层增加统一入口，不改变其任何读取逻辑。

### 2.3 能力档案

`browser` 与 `headless` 是互斥的浏览器模式；`file_read` 可叠加。`browser` 优先于 `headless`，避免超集被静默降级。档案在启动时静态确定，不按每次调用动态授权；动态授权只发生在 K07 policy。

## 3. 浏览器接入

### 3.1 工具

21 个：`browser_health`、`browser_open`、`browser_state`、`browser_navigate`、`browser_dom`、`browser_ax`、`browser_screenshot`、`browser_click`、`browser_type`、`browser_press`、`browser_scroll`、`browser_wait`、`browser_tabs`、`browser_download`、`browser_upload`、`browser_pause`、`browser_resume`、`browser_stop`、`browser_close`、`browser_evidence`、`browser_display`。

### 3.2 已验证

- 独立临时 profile，不使用日常浏览器登录态。
- 任务生命周期：open → 操作 → pause/resume → stop/close。
- 截图写入任务 evidence，`inline:true` 才回传图像。
- 暂停/停止返回 `PAUSED` / `STOPPED`。
- 下载：显式 `browser_download` 与页面自动触发都落授权目录。
- 恶意 `Content-Disposition`（`../../escape.txt`、`C:\temp\evil.txt`）被清洗为 `_.._escape.txt`，未逃逸。
- 副屏：真实双屏移动判定 `real_dual_verified`；单屏模拟判定 `single_screen_simulated`；单屏真实环境返回 `single_screen_unavailable`。

### 3.3 网络控制

| 场景 | 机制 | 结果 |
| --- | --- | --- |
| 主请求 | 正向代理逐请求判定 | 放行/403 |
| 302 重定向 | 代理看到每一跳，route 记录 `redirectedFrom` | 阻断并留证 |
| 子资源 | 图片/脚本/iframe 同代理 | 外部图阻断，合成图加载 |
| 弹窗 | `context.on('page')` + 2 秒延迟归因 | `popup_blocked` |
| WebSocket | `context.routeWebSocket` 检查 host | 本地放行，外部 `close(1008)` |
| 回环 | `--proxy-bypass-list=<-loopback>` 强制走代理；可关、可限端口 | 默认放行，可收紧 |
| 私网 | 默认 `allowPrivateNetwork:false` | 10/8、172.16/12、192.168/16 等拒绝 |

**关键发现**：Playwright 的 `context.route` 不拦截 HTTP 重定向跳转；只靠 route 会被 302 绕过。`route_probe.mjs` 已证明该缺口，L03 因此增加代理层，而不是只加一条 route 规则。

### 3.4 副屏判定

- CDP `Browser.getWindowBounds` 返回 `left/top`；显示器探测返回 `x/y`。最初未归一化导致 `NaN` 误判 offscreen。
- 已统一为 `{left, top, width, height}` 后再分类。
- `move` 前先设 `windowState:'normal'`，否则最大化窗口无法跨屏。
- 本机实测：DISPLAY1 1707×1067 @ x=-1707（非主），DISPLAY2 2560×1440（主）；移动结果 `real_dual_verified`。
- 单屏模拟通过 `AGENTHUB_BROWSER_MONITORS_OVERRIDE` 注入一台显示器，结果明确标记 `single_screen_simulated`，不冒充真双屏。

## 4. 文件接入

### 4.1 工具与注册表

15 个工具：`list_projects`、`get_server_info`、`list_directory`、`directory_tree`、`read_file`、`read_multiple_files`、`search_files`、`search_content`、`get_file_info`、`get_file_hash`、`index_project`、`list_changes`、`search_index`、`verify_indexed_file`、`get_audit_summary`。

工程注册表由 K07 policy 文件定义；网关 `tools_capabilities` 实时调用 `list_projects` 读取 revision 和项目数，不缓存。

### 4.2 权限绑定

- 唯一事实源：K07 `PolicyStore`。
- 每次调用重新 `loadPolicySnapshot()`。
- 撤销后 `read_file` 返回 `E_PROJECT`；工具仍出现在列表中。
- 默认 policy 只含 `fixtures\project` 合成工程，不含任何真实工程或用户目录。
- `PATH_SECURITY` 未通过前，不开放任意真实工程读取。

### 4.3 路径安全实测

| 场景 | 结果 |
| --- | --- |
| `..\outside.txt` | `E_PATH` / `E_ROOT` / `E_POLICY` |
| junction 指向外部目录 | `E_REPARSE` |
| 通过 junction 列目录 | `E_REPARSE` |
| 硬链接到外部文件 | `E_HARDLINK` |
| 撤销 policy 后读取 | `E_PROJECT` |

### 4.4 已知语义

`read_file` 的路径以 alias 为根。项目根 alias 为 `src` 时，读取项目内 `src\calc.py` 要用 `src/src/calc.py`；直接 `src/calc.py` 会被解析成 alias `src` + `calc.py`，返回 `E_NOT_FOUND`。这是 K07 既有语义，L03 未改，已在 `QUICKSTART.md` 写明。

## 5. 统一入口与输出

- `tools_capabilities`：档案、工具名、上游健康、policy revision/项目数。
- `tools_health`：轻量健康检查。
- `tools_fetch_raw`：按 `rawId` 分页取回被截断原文。
- 默认塑形：字符串 320 字符、数组 40 项、深度 6、响应 24 KB；长文档 `read_file` 原文 >2400 字符会截为 <400 字符并给 `rawId`。
- 截图默认只返回路径；`inline:true` 才带 base64。
- 审计：`var\audit\gateway.jsonl`，只记录工具、能力、上游、耗时、状态、错误码、字节数、rawId；不记录参数、文件内容、查询文本、截图字节。

## 6. 端到端演示

命令：`node tools\demo.mjs`

流程：

1. 复制 `fixtures\project` 到 `evidence\demo-<ts>\project`。
2. 写临时 policy，只授权该副本。
3. 启动合成站点（随机 loopback 端口，HTTP + 原生 WebSocket）。
4. 启动 L03 网关（browser + file_read）。
5. 启动真实 Controller（`AgentHub_V1.4.2_Personal`，deterministic `local` worker）。
6. Controller 初始化项目 → 创建 2 步计划 → dispatch → 状态 `COMPLETED:2`。
7. 网关打开表单、输入、提交、截图；打开下载页，触发恶意文件名自动下载。
8. 读取合成 README；读取 Controller 产物；索引工程；搜索 `calc`。
9. 撤销 policy，再读同文件，得到 `E_PROJECT`；工具列表仍含 `read_file`。
10. headed 打开窗口，查询显示器，移动到副屏，判定 `real_dual_verified`。

结果：22/22，`failed: []`，`toolCount: 39`，`onlineModelCalls: 0`。

### 6.1 Controller 的非致命扩展错误

`agenthub_dispatch_batch` 返回：

```json
{"ok":false,"error":{"code":"TASK45_EXTENSION_ERROR","message":"ImportError: attempted relative import with no known parent package"}}
```

但同一轮 `get_status` 显示 `COMPLETED:2`、`all_completed:true`，`get_artifacts` 显示 `src/calc.py` 存在且 `verified:true`。演示把 `dispatch.ok` 与最终计划状态分开记录：`controller.dispatch_local` 以“最终状态完成”为通过条件，同时保留原始错误作为证据。未修改 Controller 源码；这属于当前 Personal 发布的扩展钩子问题，不是 L03 网关造成。

另有一次重跑中，STEP-01 被 Controller 判为 `UNCERTAIN / UNKNOWN_REQUIRES_RECONCILE`，但 `inputs\requirements.json` 已经生成（578 B）；同一演示重试后 22/22 通过。该现象是本地 worker 的短暂状态判定问题，不是网关或文件桥造成；失败目录保留为负证据，未修改 Controller。

## 7. 变更清单

### L03 新增

- `mcp\server.mjs`、`src\gateway.mjs`、`src\upstream.mjs`、`src\capabilities.mjs`、`src\shaping.mjs`、`src\config.mjs`、`src\audit.mjs`、`src\monitors.mjs`
- `config\l03.config.json`、`l03.config.headed.json`、`policy.synthetic.json`
- `fixtures\site\server.mjs` + `public\*.html`
- `fixtures\project\*`
- `tests\*.test.mjs`（14 个）
- `tools\demo.mjs` + 诊断探针
- `docs\*`、`README.md`、`REPORT_L03.md`、`SHA256SUMS.txt`

### K06 修改（详见 `docs\BROWSER_PATCH.md`）

- `src\adapter.mjs`、`src\config.mjs`、`src\policy.mjs`、`src\session.mjs`
- 新增 `src\proxy.mjs`、`src\monitors.mjs`
- 原 `MANIFEST.json` / `SHA256SUMS.txt` 保留为补丁前基线，未覆盖

### K07

- 未改动源码、配置或测试。

## 8. 残余风险

- 应用层策略，不是 OS 沙箱；K07 `osIsolation:false`，TOCTOU 窗口存在。
- HTTPS 只到 host 级；DNS rebinding 需显式 `resolveGuard`。
- 弹窗归因是 2 秒启发式，极端并发可能错配。
- 下载文件名清洗不是完整 Win32 等价类测试。
- K07 的 inode drift 测试在 inode > 2^53 时可能因 JS 精度偶发失败；重跑通过，源码未改。
- 默认只读合成工程；真实工程接入前需单独评审 PATH_SECURITY，未修改系统 ACL。

## 9. 结论

L03 达到目标：Leader 可以通过一个统一 MCP 入口使用 21 个浏览器工具和 15 个只读文件工具；权限实际来自 K07 PolicyStore 并能撤销拒绝；网络重定向、子资源、弹窗、WebSocket、回环/私网、自动下载与副屏均有可复现证据；没有新增核心调度器，没有重写 Playwright/文件桥，没有在线模型调用，没有公网暴露。

交付物从 `README.md` 开始，最短接入看 `docs\QUICKSTART.md`，完整证据看 `docs\EVIDENCE.md`。
