# K06 — AgentHub Browser Workspace 交付报告

- 日期：2026-12-02
- 工作区：`<bundle>\tools\browser`
- 运行时：Node.js 22.23.2 + `playwright-core@1.64.0` + 本机已缓存 Chromium 1248（`<user-playwright-cache>\chromium-1248`）
- 结论：**可运行**。17/17 自动化测试通过，14/14 离线演示步骤通过，MCP stdio 接口与可见/无头浏览器均已实测。

## 1. 实际完成的功能

1. **独立浏览器上下文**：每个任务一个 `BrowserContext`，与用户日常 Chrome/Edge 无任何连接；默认使用 Playwright 临时 profile，启动即干净。
2. **独立 profile**：`browser_open({profile:"alpha"})` 使用 `var/profiles/<name>` 的独立持久化目录，可跨任务复用 Cookie/存储；已测试两个 profile 互不串数据。
3. **页面打开与导航**：`browser_open` / `browser_navigate`，支持 `domcontentloaded/load/networkidle/commit`，导航失败自动停止残留加载并重试一次。
4. **结构化 DOM**：`browser_dom` 注入自有 `data-ah-ref`，返回 ref、标签、角色、名称、placeholder、值、勾选、禁用、可见性、坐标、select 选项；可选缩进 DOM 大纲。
5. **可访问性树**：`browser_ax` 通过 CDP `Accessibility.getFullAXTree` 返回 role/name/value/depth，实测 46 节点。
6. **截图**：`browser_screenshot` 全页/视口 PNG，落盘到任务证据目录；`inline:true` 时 MCP 同时返回 image content。
7. **交互**：`browser_click`、`browser_type`（含 select 按 label 选择、追加/清空、回车）、`browser_press`、`browser_scroll`（滚轮或元素滚入视口）。
8. **等待**：元素可见/隐藏/挂载、文本、URL 包含、网络空闲（自建 inflight 计数 + 静默窗口）、load、固定时长。
9. **标签页**：list / new / switch / close，含 `target=_blank` 自动接管新页并记录。
10. **下载**：点击触发下载，只允许写入 `AGENTHUB_BROWSER_DOWNLOAD_ROOT`，返回 bytes + SHA-256；`../` 穿越被 `PATH_NOT_AUTHORIZED` 拒绝。未被显式接管的下载自动落到任务下载目录。
11. **上传授权**：仅接受 `AGENTHUB_BROWSER_UPLOAD_ROOTS` 内且真实存在的文件，含符号链接/路径穿越检查。
12. **异常处理**：错误统一为 `{code,message,retriable,hint,details}`；覆盖 `TIMEOUT`、`NETWORK`、`POLICY_BLOCKED`、`STALE_REF`、`PAUSED`、`STOPPED` 等；500 页面重试恢复、死端口导航失败后任务仍可继续。
13. **暂停/停止**：`pause` 后所有操作立即返回 `PAUSED`（不阻塞进程），`resume` 恢复；`stop/close` 关闭上下文并写 `summary.json`，证据保留；关闭后仍可查询归档证据。
14. **证据**：每任务 `meta.json`、`events.jsonl`（操作/导航/弹窗/下载/策略拦截/重试）、`summary.json`（计数器与动作列表）、`screenshots/`。
15. **网络策略**：默认 `sensitive_blocklist` 拦截银行/支付/赌博/赛事类主机；测试与演示使用 `local_only`；支持显式 allowlist；主框架 URL 先校验，子资源再按主机拦截。
16. **headless / 可见浏览器**：同一适配器两种模式，均实测；可见模式另有窗口边界查询/移动。
17. **副屏预留**：`browser_display` 的 `info/move` 通过 CDP `Browser.getWindowForTarget/setWindowBounds` 实现，支持 `AGENTHUB_BROWSER_SECONDARY_BOUNDS=x,y,w,h`；本机单屏实测移动成功。
18. **MCP 接口**：21 个 `browser_*` 工具，stdio JSON-RPC 2.0，支持 `initialize/ping/tools/list/tools/call/shutdown`，MCP 与直接 import 两种接入。
19. **离线演示 + 测试**：本地合成站点覆盖表单、动态、弹窗、下载、上传、标签页、滚动、500 恢复、超时；测试与演示全程不访问真实站点。

## 2. 修改文件

全部为**新增**，均在 `<bundle>\tools\browser`；未修改 `<AGENTHUB_LAB>\next_features`（不存在）、`v142_rc12_parallel\integration\final_worktree`、`preview_release` 或任何共享/首发文件。

| 目录 | 内容 |
|------|------|
| `src/` | `config.mjs` `policy.mjs` `errors.mjs` `evidence.mjs` `dom.mjs` `session.mjs` `adapter.mjs` `mcp-client.mjs` |
| `mcp/` | `server.mjs`（stdio MCP）`tools.mjs`（21 个 Schema）`agenthub-browser.config.json` |
| `fixtures/site/` | `server.mjs` + `public/*.html`（9 个合成页面） |
| `tests/` | `adapter.test.mjs`（15 项）`mcp.test.mjs`（2 项）`helpers/mcp-client.mjs` |
| `demo/` | `run_demo.mjs`（走真实 MCP 接口的端到端演示） |
| `docs/` | `MERGE_INTERFACE.md` `SECONDARY_DISPLAY.md` |
| `scripts/` | `run_demo.cmd` `run_tests.cmd` `mcp_stdio.cmd` `health.mjs` |
| 根目录 | `README.md` `package.json` `package-lock.json` `.gitignore` `REPORT_K06.md` `manifest.json` `SHA256SUMS.txt` |

依赖变更仅一项：`playwright-core` 锁定 `1.64.0`（匹配本机 chromium-1248，未重复下载浏览器）。未改动全局 AI 配置、ACL、注册表、账号凭据；未 push GitHub、未创建 Release。

## 3. 可运行程序及最短使用方法

最短路径（离线演示，约 15 秒）：

```powershell
cd <bundle>\tools\browser
node demo\run_demo.mjs
```

可见浏览器版本：

```powershell
node demo\run_demo.mjs --headed
```

接入 AgentHub（MCP）：

```json
{
  "mcpServers": {
    "agenthub-browser": {
      "command": "node",
      "args": ["D:\\AI\\AgentHubBrowser\\mcp\\server.mjs"],
      "env": {
        "AGENTHUB_BROWSER_HOME": "D:\\AI\\AgentHubBrowser\\var",
        "AGENTHUB_BROWSER_NETWORK_POLICY": "sensitive_blocklist"
      }
    }
  }
}
```

典型调用顺序：`browser_open` → `browser_dom` → `browser_click/type` → `browser_wait` → `browser_screenshot` → `browser_evidence` → `browser_close`。工作区已安装依赖，无需重新 `npm install`；换机时执行 `npx playwright install chromium`。

演示产物：

- `var\demo\run-20261202111921\demo-report.md`
- `var\demo\run-20261202111921\evidence\demo-main\summary.json`
- 同目录 9 张截图、下载文件 `downloads\demo-main\demo\invoice.txt`

## 4. 测试命令和实际结果

命令：

```powershell
cd <bundle>\tools\browser
npm test
```

实际结果（2026-12-02）：

```
# tests 17
# pass 17
# fail 0
# duration_ms 14736.82
```

覆盖点：上下文隔离、独立 profile、表单填写/选择/勾选/提交、客户端校验、动态等待、confirm/alert、下载哈希与目录穿越拒绝、上传白名单拒绝、500 重试恢复、死端口与超时后恢复、暂停/停止/证据归档、DOM/AX/截图、标签页、滚动、主机与路径策略、MCP 握手/工具列表/调用/错误码/归档证据。

演示结果：

```
演示完成：14/14 步通过
counters: ops=49, failures=2（预期的超时与越权下载）, screenshots=9, downloads=1, uploads=1, dialogs=1
```

补充验证：

- `node scripts/health.mjs` → `playwrightCore: 1.64.0`，`chromium-1248` 路径正确。
- 可见模式窗口：`INFO {left:10,top:10,width:1296,height:888}` → `MOVED {left:80,top:80,width:1100,height:720}` → 再次查询一致。

完整日志：`var\full-test.log`、`var\demo-last.log`。

## 5. 源码 SHA-256

完整清单（36 个文件）：`SHA256SUMS.txt` 与 `manifest.json`。关键文件：

```
9ed8f0885f1b7539fd67014dc705cb79390ff494864d9e70b63a9eca4b273e4e  src/session.mjs
d92fb52b7d22fd0504033e14c7ea7891a073ea47e5e2ed0d6baf40fd8f2ffe7a  src/adapter.mjs
dd8d0f30d36bbcb1fc061f32f6375e18647fba42e50c93d02a009926c5706fc2  src/policy.mjs
115072b729175825e7985096579ceddd73d72f16eeef37b8da4154d9459d4432  src/dom.mjs
81f35b852e3a5a7ce683c1b89a8627d8413dfb77de7c4a4d18c9b3c49fddeecb  src/evidence.mjs
82fdc4d284a4d7f61c06299531dcaaf1a9a15cb217135710d9334010db2b9a05  mcp/server.mjs
93ce09e75a6d4aac49a76059e88cc7f8eb84379d7dc396c9758405e4749cf2d1  mcp/tools.mjs
03b3b5d7c77a55a8feea4c107e1a19d7cfd58a38b66863155c37b1e8342940e4  demo/run_demo.mjs
44fda494ddcd0176c9a549506911ed56ed8e776b4e90be1157b9d9c9c3580520  tests/adapter.test.mjs
e094d232799b48299f51efba2e1516c7420d9160bdd32642f165c937a285cfc6  tests/mcp.test.mjs
```

`REPORT_K06.md` 自身与 `manifest.json` 不参与自哈希，避免循环。

## 6. 合并接口

详见 `docs\MERGE_INTERFACE.md`，要点：

1. **MCP 工具（首选）**：Controller/Panel 把 21 个 `browser_*` 工具按普通 MCP 注册；结果统一 `{ok:true,...}` / `{ok:false,error:{code,retriable,...}}`。
2. **进程内调用（可选）**：`import { BrowserWorkspace, loadConfig } from 'D:/AI/AgentHubBrowser/src/adapter.mjs'`；`src/mcp-client.mjs` 提供现成 stdio 客户端。
3. **证据契约**：`evidence/<taskId>/events.jsonl`、`summary.json` 字段固定，Panel 可直接读取，无需数据库迁移。
4. **零共享改动**：所有新文件在工作区内；合入只需拷贝 `src/`、`mcp/` 与 `playwright-core` 依赖。参考源码只读，不与任何 worktree 混版。

## 7. 尚未验证的能力

- **双屏/真实副屏**：只在本机单屏验证了窗口边界移动；`AGENTHUB_BROWSER_SECONDARY_BOUNDS` 指向第二显示器、以及把 Chromium 窗口嵌入 Electron 面板未实测（当前仅预留窗口控制）。
- **AgentHub Desktop 端到端**：未与真实 Panel/Controller 联调，MCP 由测试客户端与演示脚本验证。
- **真实公网页面**：按任务边界未访问任何真实比赛、金融、支付或登录型网站；复杂站点（CAPTCHA、强风控、文件选择器、跨域 iframe）未验证。
- **并发压力**：`maxTasks` 支持 4，测试最多同时 2 个任务；长时间 soak、大量标签页、内存回收未压测。
- **Linux/远程主机**：仅在当前 Windows 用户会话验证；无显示器/服务账户下的 headed 模式未验证。
- **自动下载旁路**：未显式调用 `browser_download` 的下载只做了代码路径与目录约束，未单列测试。
- **浏览器扩展/代理/证书**：不支持扩展，未验证企业代理、客户端证书、mTLS 场景。
- **file:// 页面**：实现为仅允许授权目录，未纳入自动化测试。

## 8. 真实模型调用与成本

- 在线模型调用：**0 次**。
- 未调用 DeepSeek、Codex、Gemini、Antigravity 或任何付费 Worker；未启动在线模型。
- 未消耗 API Token、未产生模型费用；仅本机 Chromium 进程与 Node 进程开销。
- 本次开发会话按公共规则使用当前开发模型，但未额外申请真实 Worker 验收。
