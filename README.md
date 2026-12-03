# AgentHub v0.4.0-preview

AgentHub v0.4.0-preview 是本地优先的个人开发版：在 L01–L05（Worker、协作、Workspace、Browser/LocalBridge、控制台）之上，把 S02–S09 八个模块收敛到**一套统一后端契约** `agenthub.v040.model/1`，并在前端提供一个八页统一控制台。它是开发版，不是稳定版，也不是多租户服务。

最短步骤见 [START_HERE.md](START_HERE.md) 与 [QUICKSTART.md](QUICKSTART.md)。

## 环境要求

| 组件 | 版本 / 安装方式 | 用途 |
| --- | --- | --- |
| Windows | Windows 10/11 | 本地控制台与 Local 执行 |
| CPython | 官方 3.12（实测 3.12.10） | 核心、MCP、八页服务 |
| Node.js | 20+，建议 22 LTS（`winget install OpenJS.NodeJS.LTS`） | Browser / LocalBridge MCP |
| Playwright | 随包 `playwright-core` 1.64.0（`tools/browser/node_modules`，单一来源） | 浏览器自动化客户端 |
| Chromium | `install-browser.cmd` 一键安装 | 实际浏览器窗口 |

`install.cmd` 不修改 PATH、注册表或全局配置。Node.js 和 Chromium 只影响 Browser MCP；不安装也可使用控制台与 Local 任务。

## 安装与启动

```bat
install.cmd
wizard.cmd --client local --mode offline --data-root <DATA_ROOT>\v0.4.0-preview
start.cmd
```

打开 `http://127.0.0.1:8765`。停止用 `stop.cmd`。默认安装不联网；`agenthub-admin.cmd runtime-doctor` 会报告可选依赖与浏览器状态。

程序根只读，所有可写状态都在数据根。数据根由 `config/data_root.json`（向导写入）或 `AGENTHUB_DATA_DIR` 唯一声明；**缺失、版本冲突或互相矛盾时所有入口拒绝启动（exit 5）**，不会回退到历史目录或作者机器路径。安装器给出的 `%LOCALAPPDATA%` 路径只是建议，不会自动生效。

## 八个一级导航（与实际后端一致）

| 页面 | 后端 |
| --- | --- |
| 首页 Home | `/api/v040/model` |
| 项目 Projects | S03 `/api/l05/projects*` + 身份解析 |
| 任务 Tasks | S02 `/api/l05/tasks*`（回读 + 草稿） |
| AI 管理 | S04 路由目录 + N05 成本 |
| 工作空间 Workspace | S05 浏览器 / S08 桌面 |
| 软件测试 Testing | S07 执行 / DUT / 缺陷三态 |
| 开发协作 Dev | S09 只读离线快照 |
| 设置 Settings | 身份 / 诊断 / 界面 / 安全 |

## 安全默认值

- 在线 Worker 默认禁用；`config/worker_policy.json` 中 Codex / Doubao / WorkBuddy 均为 `enabled=false`。
- 在线预算默认 0；只有 Local 的 `execute/plan/review` 为不限次数。
- 文件读取授权默认为空；首次启动只登记本机合成示例，且为只读。
- Panel 的预算 grant / approve / reject HTTP 接口固定返回 `410`；审批只能在本机真实控制台完成。
- Local 以当前用户权限运行，**不是操作系统沙箱**。只对可信项目使用。

## 当前限制

- 在线 Worker、真实 Windows VM、真实在线浏览器会话未验收；相关状态显示为不可用并给出启动方法，不伪装在线。
- L02/L03 使用合成 Guest / 合成网页，不代表生产浏览器或真实 VM。
- Browser 默认启用 DNS/回环防护；未在允许列表中的本地端口会被拒绝。
- `cryptography`/`cffi`/`pycparser` 是签名与本地任务执行的必需依赖；`install.cmd` 默认从包内 `wheels\` 离线安装，装不上时 `agenthub-admin.cmd runtime-doctor` 会明确报出。
- 项目许可证尚未选定；公开发布前须确认源码与第三方材料权属，本包不附 LICENSE。

更多见 [已知限制](docs/KNOWN_LIMITATIONS.md)、[MCP 接入](docs/MCP_GUIDE.md) 与 [第三方声明](THIRD_PARTY_NOTICES.md)。
