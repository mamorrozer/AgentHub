# K06 浏览器补丁说明（L03）

K06 原实现已具备 profile、任务生命周期、暂停/停止、下载、截图、证据、host 策略和 display 雏形。L03 只做**增量补丁**，没有重写 Playwright，也没有替换浏览器引擎。

补丁目录：`<bundle>\tools\browser`。原 `MANIFEST.json` / `SHA256SUMS.txt` 保留原样，作为“补丁前基线”；补丁后的文件哈希见下表。没有改动 K07。

## 变更文件

| 文件 | 状态 | 旧 SHA256 | 新 SHA256 |
| --- | --- | --- | --- |
| `src\adapter.mjs` | 修改 | `d92fb52b...ffe7a` | `dbfdcc8e...074f0` |
| `src\config.mjs` | 修改 | `cc6606b2...d42e5` | `36ce9f55...8c8e8` |
| `src\policy.mjs` | 修改 | `dd8d0f30...06fc2` | `605d2def...22c00` |
| `src\session.mjs` | 修改 | `9ed8f088...73e4e` | `fcf2dabf...d5e67` |
| `src\proxy.mjs` | 新增 | — | `22cb20ee...ecd54` |
| `src\monitors.mjs` | 新增 | — | `29664566...1cbac` |

完整哈希：

```text
dbfdcc8e2777acfcb9826b6b71d35d751518f2824ce16c410256fdd8790074f0  src/adapter.mjs
36ce9f55ec913490a3d006b3b9ef9dba4c604467eafdea09bc38fc2b59f8c8e8  src/config.mjs
605d2defd88602f60b53815fdee90538a106399aff60e5d89f3d3b53ab022c00  src/policy.mjs
fcf2dabf22d8387a5106f1479cdd4933c1b0dd546cd10a1142b6b5572a4d5e67  src/session.mjs
22cb20eef434bb0731ca84e67b249304a69ec3fb3a2516073ab8312ec6aecd54  src/proxy.mjs
2966456680d05939d7922356d61f98b87cfc78ff20d362470066977f1421cbac  src/monitors.mjs
```

## 为什么需要改

原有 `context.route` 能看到页面请求，但 **看不到 HTTP 重定向的后续跳转**。`route_probe.mjs` 验证结果：

- 初始请求触发 `ROUTE`；
- 302 目标只触发 `request`，不触发 `ROUTE`；
- 因此“先放行一个合法 host，再 302 到外部 host”可以绕过 route。

单纯在 `page.on('request')` 里记录不够，因为请求已经发出。解决办法是把策略下沉到**正向代理**：让 Chromium 的所有 HTTP(S)/WS 流量都经过 `PolicyProxy`，由代理逐请求判定；同时保留 route 作为页面级可见性与证据补充。

## 各文件职责

### `src\proxy.mjs`（新增）

- 监听 `127.0.0.1:0`，随机端口；不对外监听。
- HTTP：解析 absolute-form URL，按 `hostPolicy` 判定；拒绝返回 `403 policy blocked`。
- HTTPS：`CONNECT host:port` 先判定，再建隧道；隧道内只到 host 级。
- WebSocket upgrade：同样先判定 host，再转发。
- 可选 `resolveGuard`：放行前 DNS 解析，拒绝解析到私网/回环的域名。
- 阻断回调写入 `policy_block` 证据。

### `src\session.mjs`

- 每个任务启动代理，Chromium 用 `--proxy-server` 指向它，并加 `--proxy-bypass-list=<-loopback>`，强制回环也走代理。
- `context.routeWebSocket` 检查 host；拒绝时 `close(1008)` 并记录 `policy_block(kind=websocket)`。
- `page.on('request')` 对 `redirectedFrom` 记录 `policy_block(kind=redirect)`；代理已经实际阻断，这里只做归因。
- `context.on('page')` 确认 popup 后，把 2 秒内的 `lastPolicyBlock` 关联为 `popup_blocked`。
- 下载：不依赖 `browser_download`，`acceptDownloads` + 文件名清洗 + 目标根校验；`download_event` / `download_saved` 记录实际路径。
- display：`move` 前先设 `windowState:'normal'`；CDP bounds 用 `left/top`，monitor probe 用 `x/y`，统一归一化后再分类。
- 显示器分类：`real_dual_verified` / `single_screen_simulated` / `single_screen_unavailable` / `offscreen`，不把模拟冒充真实双屏。

### `src\policy.mjs`

- 保留原有金融/支付/竞赛 host 黑名单。
- 新增 loopback 开关、loopback 端口白名单、私网开关、额外 blocked pattern。
- 私网判定覆盖 IPv4 10/8、127/8、192.168/16、172.16/12、169.254/16、0/8、100.64/10，以及 IPv6 fc/fd/fe8-feb/::ffff:127。
- 默认 `allowLoopback:true`（兼容原行为），`allowPrivateNetwork:false`；`local_only` 下公网一律拒绝。

### `src\adapter.mjs` / `src\config.mjs`

- 增加 `resolveGuard`、`allowLoopback`、`loopbackPorts`、`allowPrivateNetwork`、`allowedHosts`、`extraBlockedHostPatterns`、`monitorsOverride`、`secondaryBounds` 的配置与环境变量。
- 启动/关闭代理；把代理端口传给 Chromium。
- 不改任务生命周期、不改证据格式、不改 MCP 工具名。

### `src\monitors.mjs`（新增）

- Windows 显示器探测：PowerShell 读取 `System.Windows.Forms.Screen`，返回 `x/y/width/height/primary`。
- 支持 `AGENTHUB_BROWSER_MONITORS_OVERRIDE` 注入 JSON，用于单屏模拟测试。
- `classifyPlacement` 把窗口矩形与显示器矩形做包含/交叠判断，输出明确 mode。

## 验证

| 套件 | 结果 | 日志 |
| --- | --- | --- |
| K06 原测试（补丁前基线） | 17/17 | `<bundle>\tools\browser\var\l03_baseline_test.log` |
| K06 原测试（补丁后） | 17/17 | `<bundle>\tools\browser\var\l03_after_patch_test.log` |
| K06 策略/代理探针 | 通过 | `<bundle>\tools\browser\var\l03_proxy_test.log` |
| L03 统一网关测试 | 14/14 | `<AGENTHUB_LAB>\next_integration\L03_tools\var\l03_test_3.log` |
| 端到端 demo | 22/22 | `<AGENTHUB_LAB>\next_integration\L03_tools\evidence\demo-202612021325067\report.md` |

## 补丁边界

- 没有重写 Playwright，没有换浏览器内核，没有改 K06 的 MCP 工具清单。
- 没有改 K07。
- 没有改系统代理、系统 ACL 或用户日常浏览器配置。
- 代理是应用层网络控制，不是 OS 沙箱；HTTPS 只到 host 级，DNS rebinding 需显式开启 `resolveGuard`。
- 原 `MANIFEST.json` 未更新，这是有意的：它标识补丁前基线。补丁后完整性以上表与 L03 `SHA256SUMS.txt` 为准。
