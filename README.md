<p align="center">
  <img src="docs/assets/agenthub-console-preview.svg" alt="AgentHub 八页控制台界面示意" width="100%">
</p>

<h1 align="center">AgentHub</h1>

<p align="center"><strong>本地优先的个人 Agent 工作台</strong><br>把 Worker、协作、Workspace 与 Browser / LocalBridge 放进一套 Controller。</p>

<p align="center">
  <a href="https://github.com/mamorrozer/AgentHub/releases/tag/v0.2.0-preview">v0.2.0-preview</a>
  · <a href="START_HERE.md">快速开始</a>
  · <a href="REPORT_v0.2.0-preview.md">验收报告</a>
</p>

> 当前为个人预览候选，不是稳定版，也不是多租户服务。在线 Worker 默认禁用，在线预算为 0。

---

AgentHub v0.2.0-preview 将 L01–L05 的 Worker、协作、Workspace、Browser / LocalBridge 与八页控制台整合到一套 Controller、授权和配额账本。

最短步骤见 [START_HERE.md](START_HERE.md)，本轮实测与边界见 [REPORT_v0.2.0-preview.md](REPORT_v0.2.0-preview.md)。

## 环境要求

| 组件 | 版本 / 安装方式 | 用途 |
| --- | --- | --- |
| Windows | Windows 10/11 | 本地控制台与 Local 执行 |
| CPython | 官方 3.12（实测 3.12.10）：`winget install --id Python.Python.3.12 -e`，或从 python.org 安装并勾选 Add Python to PATH | 核心、MCP、八页服务 |
| Node.js | 22 LTS，建议 `winget install OpenJS.NodeJS.LTS` | Browser / LocalBridge MCP |
| Playwright | 随包 `playwright-core` 1.64.0，无需 npm 安装 | 浏览器自动化客户端 |
| Chromium | `install-browser.cmd` 一键安装 | 实际浏览器窗口 |

`install.cmd` 只检测官方 Python 3.12，不会自动安装 Python 或修改 PATH；Node.js 同样需先单独安装。Playwright 客户端已随包，Chromium 由 `install-browser.cmd` 下载到当前用户缓存。Node.js 和 Chromium 只影响 Browser MCP；不安装也可使用八页控制台与 Local 任务。

## 安装与启动

```bat
install.cmd
install-browser.cmd
doctor.cmd
start.cmd
```

打开 `http://127.0.0.1:8765`。停止用 `stop.cmd`。默认安装不联网；`doctor.cmd` 会报告可选 Python 包和浏览器依赖状态。

## 八页控制台

Home / AI / Tasks / Workspace / Cost / Files / History / Settings。

- **Home**：一句话目标、生成计划、Local 试跑、当前项目与最近产物。
- **AI**：客户端安装/认证/预算/在线验证分开显示；未验证不会显示成“可在线调用”。
- **Tasks**：运行、失败、排队、完成分组；暂停/继续/停止只对真实存活进程开放。
- **Workspace**：合成 Workspace 连接、截图、暂停/恢复/停止；真实 Windows VM 未验收。
- **Cost**：LIVE / 估算 / UNKNOWN 分开；预算申请只能创建 pending。
- **Files**：项目读取授权撤销/恢复；撤销写入核心授权层和 K07 PolicyStore。
- **History**：会话接续、交接文档、事件时间线。
- **Settings**：运行环境、模式、路由只读矩阵、L01–L04 接入状态。

## 安全默认值

- 在线 Worker 默认禁用；`config/worker_policy.json` 中 Codex / Doubao / WorkBuddy 均为 `enabled=false`。
- 在线预算默认 0；只有 Local 的 `execute/plan/review` 为不限次数。
- 文件读取授权默认为空；首次启动生成合成示例，但不会自动向 K07 授予读取权限。
- Panel 的预算 grant / approve / reject HTTP 接口固定返回 `410`；审批只能在本机 `agenthub-admin.cmd` 的真实控制台完成。
- Local 以当前用户权限运行，**不是操作系统沙箱**。只对可信项目使用。

## 当前限制

- 在线 Worker 与真实 Windows VM 未验收；相关状态显示为实验性或未配置，不阻塞本地使用。
- L02/L03 使用合成 Guest / 合成网页，不代表生产浏览器或真实 VM。
- Browser 默认启用 DNS/回环防护；未在允许列表中的本地端口会被拒绝。
- `doctor.cmd` 可能报告 `cryptography` 等可选依赖缺失；需要引擎签名时运行 `install.cmd --with-deps`。
- 项目许可证尚未选定；公开发布前须确认源码与第三方材料权属。

更多见 [已知限制](docs/KNOWN_LIMITATIONS.md) 和 [第三方声明](THIRD_PARTY_NOTICES.md)。

English: [README.en.md](README.en.md)
