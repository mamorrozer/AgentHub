# AgentHub v0.2.0-preview

第二版个人本地预览候选。把 L01–L05 整合到一套 Controller、授权与配额账本，并保留统一的八页控制台。

## 亮点

- L01 Worker 注册、授权、配额、执行、会话与产物统一接入。
- L04 多 AI 协作、成本路由、跨进程幂等和失败恢复。
- L02 Workspace / Computer Use 与 L03 Browser / LocalBridge MCP 随包捆绑。
- 八页控制台：Home / AI / Tasks / Workspace / Cost / Files / History / Settings。
- Panel 预算审批固定关闭（HTTP 410）；仅本机 `agenthub-admin.cmd` 人工控制台可审批，并发原子幂等。
- 文件权限撤销同时作用于核心授权层与 K07 PolicyStore。

## 安装

需要 Windows 10/11、官方 CPython 3.12（`winget install --id Python.Python.3.12 -e`，或 python.org 安装器并勾选 Add Python to PATH）。Browser MCP 另需 Node.js 22（`winget install OpenJS.NodeJS.LTS`）和 Chromium。

```bat
install.cmd
install-browser.cmd   :: 可选，Browser MCP 需要
start.cmd
```

打开 <http://127.0.0.1:8765>。详见 [START_HERE.md](START_HERE.md)。

## 默认安全值

- 在线 Worker 默认关闭；在线预算为 0；文件读取授权为空。
- 默认不产生真实在线模型请求。
- Local 以当前用户权限运行，不是操作系统沙箱。

## 已验证

- 八页控制台、Local 三步确定性任务、L04 fixture 假 Worker、L03 Controller/Browser/LocalBridge、L02 合成 Workspace。
- 同一审批请求并发提交只产生一次 `quota.grant`。
- 最终 ZIP 的安装、启动、Local、MCP 与浏览器冒烟见 [REPORT_v0.2.0-preview.md](REPORT_v0.2.0-preview.md)。

## 不承诺 / 实验性

- 在线 Worker 与真实 Windows VM 未验收，保持实验性或默认关闭。
- L02/L03 使用合成 Guest / 合成网页，不是生产浏览器或真实 VM。
- F05 历史 `BLOCKED` 记录保持不变；未要求所有历史测试全绿。
- 项目许可证尚未选定，公开发布前须完成权属审核。

## 校验

- `MANIFEST.json`：文件清单、大小、SHA-256、构建排除规则。
- `SHA256SUMS`：包内文件校验。
- `AgentHub_v0.2.0-preview.zip.sha256`：ZIP 整体校验。
