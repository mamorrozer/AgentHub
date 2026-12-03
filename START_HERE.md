# AgentHub v0.2.0-preview 最短使用指南

## 1. 安装（只做一次）

要求 Windows 10/11 + 官方 CPython **3.12**（实测 3.12.10）。不需要管理员权限。未安装时先执行 `winget install --id Python.Python.3.12 -e`，或用 python.org 安装器并勾选 Add Python to PATH；`install.cmd` 只检测，不自动安装。

```bat
install.cmd
```

离线安装即可启动八页控制台。Browser MCP 另需 Node.js 22；Chromium 用一键入口安装：

```bat
install-browser.cmd
```

`playwright-core` 1.64.0 已随包放在 `tools\browser\node_modules`；`install-browser.cmd` 只安装 Chromium 运行时，不修改全局 npm 配置。没有 Node.js 时先安装 `winget install OpenJS.NodeJS.LTS`。

## 2. 启动 / 停止

```bat
start.cmd
```

打开 <http://127.0.0.1:8765>。停止：

```bat
stop.cmd
```

运行数据写在 `data\`；不要把这个目录打包或公开。

## 3. 预算审批（只有人工控制台通道）

面板不再提供在线 Grant 按钮；`settings/grant`、`budget/approve`、`budget/reject` 三个 HTTP 接口固定返回 `410`。

```bat
agenthub-admin.cmd budget-list
agenthub-admin.cmd budget-approve <request-id>
agenthub-admin.cmd budget-reject <request-id> "原因"
```

`budget-approve` 必须在真实交互式控制台运行，并输入请求里的确认短语；同一请求并发审批只会调用一次 `quota.grant`。

## 4. 默认安全值

- 在线 Worker 默认禁用；Codex / Doubao / WorkBuddy 都是 `enabled=false`。
- 在线预算为 0；只有 Local 的确定性任务不限次数。
- 文件读取授权为空；首次启动生成合成示例，但不会自动授予 K07 读取。
- 默认不产生真实在线模型请求；在线 Worker 与真实 Windows VM 仍是实验性/未配置。

## 5. 现在能实际用什么

- 八页控制台：Home / AI / Tasks / Workspace / Cost / Files / History / Settings。
- Local 确定性任务：需求、测试、审查三步；真实子进程和真实产物哈希。
- Controller MCP：`personal\controller\mcp_server.py`（Python 3.12）。
- L03 MCP 网关：Browser + Local Bridge；实验性、本机合成页面、DNS/回环防护默认开启。
- L02 合成 Workspace：连接、截图、暂停/继续、停止；实验性，未验收真实 Windows VM。

## 6. 当前不承诺

- 在线 Worker（doubao/codex 等）默认关闭，未配置、未验收；不产生真实在线模型请求。
- L02/L03 是随包捆绑的本地合成/桥接能力，不等于真实 VM 或生产浏览器。
- `doctor.cmd` 可能报告 `cryptography` 等可选依赖缺失；本地八页与 Local 路径不需要它。需要引擎签名时运行 `install.cmd --with-deps`。
- 完整验收数字见 `REPORT_v0.2.0-preview.md`；逐页能力矩阵在控制台 Settings / Cost 页。
