# S05 运行手册

## 前置

- Node 22 LTS，Python 3.12/3.13（与发行包 `VERSION.json` 的 `python` / `node` 一致）。
- K06 浏览器包：按顺序找 `<程序根>\tools\browser`、`<程序根>\tools\l03`；
  都没有时**停止**并提示 `AGENTHUB_BROWSER_WS_K06_ROOT`，不猜测、不回退到任何开发机目录。
  显式指定时：
  ```powershell
  $env:AGENTHUB_BROWSER_WS_K06_ROOT = '<AGENTHUB_ROOT>\tools\browser'
  ```
- 端口：面板 `127.0.0.1:8799`，合成站点 `127.0.0.1:8899`，两者都在 loopback 白名单内。

## 常用入口

| 目的 | 命令 |
| --- | --- |
| 起面板 + 工作空间窗口 | `start.cmd` 或 `python -m agenthub_browser_workspace start` |
| 只起面板（不弹窗） | `python -m agenthub_browser_workspace start --no-window` |
| 无头自检演示 | `scripts\demo.cmd`（`demo --headless`） |
| 有头演示 | `python -m agenthub_browser_workspace demo --headed` |
| 完整验收 | `scripts\acceptance.cmd` |
| 单元测试 | `scripts\tests.cmd` |
| 窗口放置自检 | `scripts\window.cmd` |
| 停掉本次启动的进程 | `scripts\stop.cmd` |

`start` 会把配对 token 写到 `var\run\pair.token`，面板地址写到 `var\run\panel.json`，
然后阻塞等待；Ctrl+C 或关闭窗口后 `manager.shutdown()` 释放所有桥接。

## 面板配对（为什么不能直接点链接）

面板只绑 127.0.0.1，但仍要求配对：

1. 浏览器请求 `/` 时带 `X-S05-Pair: <pair.token>`；
2. 服务端比较后下发 `s05sid`（HttpOnly / SameSite=Strict）并 303 到 `/`；
3. 之后所有 POST 需要 `X-S05-Panel: 1` 且 Origin 同源。

`ui_window.mjs` 用 `extraHTTPHeaders` 发第一步，token 不出现在 URL 或页面里。

## 数据目录

```
var/
├── state/workspaces.json      工作空间登记（原子写）
├── workspaces/<ws>/           每 ws 的 browser_home / profiles / payloads / logs / ops.jsonl
├── live/<ws>/frame.jpg        实时帧（保留 8 张）
├── archive/<ws>/run-<stamp>/  归档
└── run/{pair.token,panel.json}
```

删除 `var/` 等于清空所有工作空间与归档，不影响用户浏览器。

## 关键环境变量

| 变量 | 作用 |
| --- | --- |
| `AGENTHUB_BROWSER_WS_K06_ROOT` | 指定 K06 包路径 |
| `AGENTHUB_BROWSER_WS_CONFIG` | 指定配置文件 |
| `AGENTHUB_BROWSER_MONITORS_OVERRIDE` | 显示器列表 JSON（测试/固定布局） |
| `S05_ALLOW_EDGE_FALLBACK=1` | Chromium 启动失败时用隔离 msedge profile（默认关） |
| `S05_PANEL_DEBUG=1` | 打开面板 HTTP 日志 |

## 常见问题

**8799/8899 被占用**：上一次异常退出可能留下 site 进程。先 `scripts\stop.cmd`，再
`cmd /c "netstat -ano | findstr :8899"` 找到 PID 后只杀该进程；不要按镜像名批量杀
`chrome.exe`（会伤到用户浏览器）。

**显示器被识别成单屏**：PowerShell 的 `System.Windows.Forms.Screen` 偶尔在负载高时超时。
`manager.monitors()` 会重试两次并把结果通过 override 固定给 K06；仍失败则退化为
`single_screen_simulated`，UI 会明示。

**工作空间窗口没出现**：看 `var\logs\ui-window.log`。Chromium 启动失败默认不静默回退 Edge，
避免把“窗口”伪装成用户浏览器；需要时才设 `S05_ALLOW_EDGE_FALLBACK=1`。

**配对失败**：token 有 90 秒窗口；重新 `start` 会重写 token。`var\run\pair.token` 不要外传。

**关闭后仍有 chrome.exe**：工作空间关闭会 `taskkill /T` 桥接进程树。若被外部强制杀过，
用 `scripts\stop.cmd` 清理登记过的 PID；再确认 `Get-Process chrome` 里没有带 S05 profile 的实例。
