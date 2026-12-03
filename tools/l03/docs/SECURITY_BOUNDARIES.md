# L03 安全边界与残余风险

本文只记录已经验证的行为和仍然存在的风险，不把“应用层检查”包装成“系统级隔离”。

## 1. 浏览器网络控制

### 已实现

| 面 | 控制方式 | 验证 |
| --- | --- | --- |
| 主请求 | `PolicyProxy` 正向代理，逐请求按 host/port 判定；拒绝返回 403 `policy blocked` | `browser-hardening.test.mjs` |
| HTTP 重定向 | 代理看到每一跳；`page.on('request')` 用 `redirectedFrom` 记录 `policy_block(kind=redirect)` | redirect 测试通过 |
| 子资源 | 图片、脚本、iframe 等同样经过代理；放行合成图、拒绝外部图 | sub-resource 测试通过 |
| 弹窗 | `context.on('page')` 确认 popup 后，把 2 秒内的 `lastPolicyBlock` 归因为 `popup_blocked` | popup 测试通过 |
| WebSocket | `context.routeWebSocket` 检查 host；本地 echo 放行，外部 socket `close(1008)` | ws 测试通过 |
| 回环地址 | 默认允许 loopback，但可关、可限定端口；`--proxy-bypass-list=<-loopback>` 强制 loopback 也走代理 | 策略单测 + 合成站点 |
| 私网地址 | 默认 `allowPrivateNetwork:false`；10/8、172.16/12、192.168/16、169.254/16 等拒绝 | 策略单测 |
| 自动下载 | 不依赖 `browser_download`；`acceptDownloads` + 文件名清洗 + 目标根校验；恶意 `Content-Disposition` 也只能落在授权下载根 | 下载测试 + demo |
| 独立 profile | 每次任务使用临时 profile，不加载日常浏览器登录态 | demo `gateway.profile` |
| 截图证据 | 截图落在任务 evidence 目录；`inline:true` 才返回 base64 | demo `browser.screenshot` |

### 未覆盖 / 残余风险

1. **HTTPS 只到 host 级。** `CONNECT` 隧道建立后，代理看不到 TLS 内的 URL、路径、Header 或子资源 host。放行一个 HTTPS host，就等于放行该 host 上的所有路径。
2. **DNS rebinding。** `resolveGuard` 默认 `false`；只有显式开启后，代理才会在放行前做 DNS 解析并拒绝解析到私网的域名。未开启时，一个公网域名可以在 TTL 后解析到内网地址。
3. **代理不是沙箱。** 浏览器进程、渲染进程、插件、Chromium 0-day 都不在代理的控制范围内；代理只约束 HTTP(S)/WS 流量。
4. **弹窗归因为启发式。** 用“2 秒内最后一次 block”关联 popup，极端并发下可能把另一个页面的 block 归给 popup。测试只覆盖单弹窗场景。
5. **WebSocket 升级的 HTTP 请求。** WS 走 `routeWebSocket`；非 WS 的 `Upgrade` 走代理 `tunnelUpgrade`，两者路径不同，测试覆盖的是前者。
6. **下载文件名清洗是跨平台近似。** Windows 保留名（`CON`、`NUL` 等）、尾随点/空格、Unicode 归一化只做了常规清洗；没有做完整的 Win32 文件名等价类测试。
7. **单屏模拟不是双屏证明。** `AGENTHUB_BROWSER_MONITORS_OVERRIDE` 只用于测试分类逻辑；结果标记为 `single_screen_simulated`，不能作为真实副屏验收。

## 2. 文件读取边界

### 已实现

- 只读：K07 不提供写、删除、重命名工具。
- 授权：只来自 policy 文件；撤销后实际返回 `E_PROJECT`。
- 路径：拒绝 `..`、绝对路径、盘符、根外路径。
- Windows 重解析点：junction/symlink 读取返回 `E_REPARSE`；通过 junction 列目录也拒绝。
- 硬链接：link count > 1 返回 `E_HARDLINK`。
- 索引：`index_project` 只索引授权根；`search_index` 返回 `matches`，路径带 alias 前缀。
- 输出：长文本截断，raw store 有 TTL；不把整棵目录树默认返回。

### 未覆盖 / 残余风险

1. **TOCTOU。** `realpath` 校验与 `open` 之间仍有窗口；攻击者可在窗口内替换为 junction/硬链接。当前是应用层检查，不是句柄级锁定。
2. **`osIsolation:false`。** K07 进程与网关同用户运行；被攻破的网关或 K07 进程仍可读当前用户可读的任何文件。策略只约束“通过工具发起的读取”，不约束进程本身。
3. **索引与读取的一致性。** `index_project` 生成哈希后，文件可能被原地改写；`verify_indexed_file` 可发现，但默认 `read_file` 不做逐次哈希比对。
4. **policy 文件本身。** 能改 policy 的人就能授权；L03 不校验 policy 的签名或来源，只信任本地文件。
5. **别名语义。** `read_file` 的路径以 alias 为根；`src/calc.py` 会被当成 alias `src` + `calc.py`，实际应使用 `src/src/calc.py` 读取项目内的 `src/calc.py`。这是 K07 的既有语义，L03 未改；使用指南已写明，避免误读。
6. **大文件与并发。** K07 限制单文件 2 MB、并发 8；超限返回错误，不会自动分块读取整个大文件。

## 3. 网络与部署边界

- 网关只监听 **stdio**，不监听 TCP 端口。
- 没有公网入口、反向代理、ngrok/Cloudflare Tunnel 或远程 MCP 暴露。
- Controller 仍是原来的本地 Python MCP；L03 没有新增调度器、队列或守护进程。
- 演示只使用 `127.0.0.1` 合成站点；不使用日常浏览器 profile，不访问真实网站。
- 没有调用任何在线模型；Controller 使用 deterministic `local` worker。

## 4. 明确未做的事

- 未修改系统 ACL、未创建低权限账户、未启用 AppContainer。
- 未实现受限读取进程（方案 A）。
- 未实现隔离快照读取（方案 B）。
- 未实现句柄级校验（方案 C）。
- 未接入公网或远程隧道。
- 未把 `PATH_SECURITY` 标记为通过；默认 policy 只含合成工程。
- 未修改 K07 源码；K06 仅做策略/代理/显示器相关补丁，见 `docs\BROWSER_PATCH.md`。

## 5. 验收建议

1. 先跑 `node --test tests\*.test.mjs`，确认 14/14。
2. 再跑 `node tools\demo.mjs`，确认 22/22，且报告里 `displayMode` 为 `real_dual_verified`（真实双屏）或明确标注模拟。
3. 检查 `evidence\demo-*\report.json` 的 `policy.revoked_read_denied`，不要只看工具列表。
4. 检查 `evidence\demo-*\gateway\browser\evidence\*` 的 `policy_block`、`download_saved`、`display_move` 事件。
5. 任何真实工程接入前，先单独评审 PATH_SECURITY 与 TOCTOU 方案；未通过前不要把真实路径写进 policy。
