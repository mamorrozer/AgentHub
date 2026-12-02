# AH-NEXT-12 · WorkBuddy API 与隔离支线

日期：2026-11-29（香港时间）  
范围：仅在 `workstreams/workbuddy`；冻结源码和系统账户 / 全局安全配置未修改。

## 结论

- 官方 WorkBuddy Open API 确实提供 PC 本地助理在线状态、发消息、查询历史的 HTTPS 接口。旧 v0.2.9 `WorkBuddyGuiAdapter` 只报 `MANUAL_REQUIRED`，现在有了可实现的官方 API 路线。
- 已建立隔离的 API Adapter 候选和 loopback 模拟 HTTP 测试；8/8 通过。覆盖请求体与路径、在线响应、消息响应、增量查询、HTTP/API 错误、取消能力诚实映射、POST 超时标记 `UNCERTAIN` 且不重试，以及禁止 HTTP 重定向携带 Authorization。
- **真实 WorkBuddy API / OAuth 未调用；`WORKBUDDY_API_PASS` 仍未满足。** 测试使用本地假服务和仅测试用 Authorization 值，不是真实令牌或真实调用。
- 合成文件交接两端 SHA-256 相同。Windows 低权限用户的 ACL 拒绝测试未执行，因此 OS 隔离为 `NOT_VERIFIED`。

## 官方 API 与授权事实

WorkBuddy 开放平台官方文档说明：

- 本地助理状态：`GET /openapi/v2/localassistant`，需要 `user.localassistant.readable`。
- 发送消息：`POST /openapi/v2/localassistant/message`，需要 `user.localassistant.invokable`；body 是 `{"content": "...", "msg_type": "text"}`，成功返回 `message_id`。
- 消息历史/增量：`GET /openapi/v2/localassistant/message?message_id=<id>`，也需要 readable scope。文档描述的是消息历史和增量数据，没有为单次消息提供明确终结事件、独立会话 ID、resume 或 cancel 路由。
- OAuth 2.1 授权码流程使用 `/openapi/v2/authorize`，回调包含一次性 `code` 和 `state`；需校验 state，再由服务端向 `/openapi/v2/token` 兑换凭证。`client_secret` 不可放到前端或桌面安装包。只申请本地助理所需的最小 scopes。
- 官方文档存在有效期表述差异：第三方应用介绍页说 access token 有效 24 小时，而 Open API token 响应字段示例为 `expires_in: 3600` 秒。实现时应按实际响应 `expires_in` 管理过期，不硬编码任一值。

来源：[WorkBuddy 第三方应用与 OAuth 文档](https://open.workbuddy.cn/docs/third-party-app)、[WorkBuddy Open API：授权及本地助理接口](https://open.workbuddy.cn/docs/openapi)。

## 人工授权准备步骤

1. 用户在 WorkBuddy 开放平台登录开发者账号，登记适用的第三方应用类型（硬件接入应用可申请本地助理 scope），填写并登记 HTTPS OAuth callback。
2. 仅申请 `user.localassistant.readable` 与 `user.localassistant.invokable`，说明为何需要查询在线、发送消息和读取历史；提交审核并等待启用。
3. 在正式服务端配置应用身份；`client_secret` 仅服务端使用，不能进入源码、日志、前端或 AgentHub 工作目录。
4. 用户通过浏览器访问授权页并确认最小权限。服务端以一次性 code 换取 access / refresh 凭证；校验随机 `state`，redirect URI 必须与登记值完全一致。
5. 由授权用户和 WorkBuddy 管理员确认授权目标及可执行范围后，才另行安排真实合成 canary。此次未进行以上登录、注册、授权或凭证兑换步骤。

## 候选实现

文件：`workbuddy_openapi.py`。仅在独立支线，可供 Leader 后续整合。

| 操作 | 候选结果 | 依据/限制 |
|---|---|---|
| `discover` | `NOT_VERIFIED` | 文档没有发现/能力枚举路由 |
| `health_check` | 有凭证时查询在线状态 | 官方 status route；网络/权限错误为 BLOCKED |
| `dispatch` | POST 文本并返回 `message_id` | 不声称 session_id；超时后 POST 结果为 UNCERTAIN |
| `poll` / `watch` / `transcript` | 按 message_id 增量读取消息 | 本地内存 run→message 映射；重启后不能恢复 |
| `ensure_session`, `launch`, `cancel`, `resume` | `UNSUPPORTED` | API 文档未提供相应能力 |
| `status`, `get_result`, `reconcile` | `NOT_VERIFIED` | 没有单次 run 生命周期终结事件或持久化映射 |

代码拒绝非 HTTPS 的非 loopback 地址，禁用 HTTP redirect 跟随，错误摘要不包含 Authorization、响应原文或 provider exception，任何 POST 传输超时都不自动重试。正式接入前仍需与 v0.3.0 的统一 `AgentAdapter` envelope、统一错误分类及 Leader 事件账本对接；这个候选目前不应直接作为生产 adapter。

## 模拟 API 验证

执行器：Python 3.13.12（本机 `.workbuddy` 独立解释器）。本次不用全局/系统 Python 3.14；此前该解释器在标准库 `tokenize.py` 读取时报 `PermissionError`。

命令：

```powershell
$env:PYTHONPATH='<dev-root>\lab\ah_next_12\workstreams\workbuddy'
& '<user-profile>\.workbuddy\binaries\python\versions\3.13.12\python.exe' -m unittest discover -s '<dev-root>\lab\ah_next_12\workstreams\workbuddy\tests' -p 'test_workbuddy_openapi.py' -v
```

结果：8 tests, 8 passed, 0 failed。完整输出保存在 `evidence/unit-tests.log`。mock server 只绑定 `127.0.0.1`；测试假 Authorization 值不会被写入返回结果。无真实 token、无 OAuth、无公网 WorkBuddy API 请求。

## 合成文件交接

`handoff/in/synthetic_task.json` → `handoff/out/synthetic_task.json`；合成标记 `WB-SYNTH-12`。源与目标 SHA-256 均为：

`0297aa3bab9ae8a7dac2b223e0ae190e5686983dd6ebcf35702a3b290bad633a`

校验记录：`evidence/file_handoff.json`（`match: true`）。

## 隔离可用性与计划

只读探测记录：`evidence/isolation_probe.json`。

- Windows 11 Home Chinese，build 26100。未更改 Windows 账户、策略或 ACL。
- WSL 2 可见 Ubuntu-22.04 与 docker-desktop 两个发行版，但本次探测均为 `Stopped`。WSL 2 适合隔离 Linux 构建环境；微软文档指出 Windows 驱动器访问仍通过当前 Windows 用户权限，且可通过 Windows 互操作访问文件/程序，因此仅将项目放进 WSL 不构成对同一宿主文件权限的硬边界。
- Docker CLI 存在；Docker daemon 未连接，`docker-desktop` distro 停止。探测期间 Docker 配置读取返回 Access denied，未重试或调整权限。Docker Desktop WSL2 后端使用 WSL 2；容器通过 bind mount 得到的宿主目录权限需显式最小化。Docker 官方称 Hyper-V / Docker VMM 可提供 VM 边界；Enhanced Container Isolation 需 Business 许可及符合版本条件，本机未验证可用。
- VMware Workstation / VMX 进程正在运行；未读取 VM 内容、共享目录、剪贴板或配置，因而不知道当前 VM 是否采用共享文件夹、拖放、剪贴板或网络桥接。虚拟机作为独立 guest OS 可提供更强边界，但只有禁用共享目录、拖放/剪贴板/USB 直通、使用隔离网络，并验证 host 文件拒绝访问后才能计 PASS。
- 推荐验证顺序：专用 Windows 标准账户 + 精确目录 NTFS DACL（最直接检验 Host 文件拒绝）；若需要更强进程/内核隔离，使用关闭共享集成的 VMware VM；Docker 需先确认受支持后端、最小挂载和增强隔离能力；WSL2 作为开发环境而不是 OS sandbox。

后续由有权限的管理员在独立测试机按预案实施：建标准账户；保护 Leader DB/证据目录，仅 Leader 授权；仅给 runner 的明确工作目录所需读写权；设置并复查继承和 owner；以两个真实账户分别读取对方 sentinel 文件和 SQLite，记录调用身份、ACL、错误码、时间及 SHA；被拒绝访问作为必需负向断言；结束后恢复 ACL、删除测试账户，并保存回滚记录。只有观察到被拒绝访问，才可升 `FENCING_PASS`。

### WSL2 / Docker / VMware 官方资料

- [Microsoft：WSL 文件权限](https://learn.microsoft.com/en-us/windows/wsl/file-permissions)、[Windows 与 WSL 互操作](https://learn.microsoft.com/en-us/windows/wsl/interop)。
- [Docker Desktop WSL2 backend](https://docs.docker.com/desktop/features/wsl/)、[Windows 安装与 backend 支持](https://docs.docker.com/desktop/setup/install/windows-install/)、[Enhanced Container Isolation](https://docs.docker.com/desktop/enterprise/hardened-desktop/enhanced-container-isolation/)。
- [Broadcom：Workstation Shared VM 与共享功能的影响](https://knowledge.broadcom.com/external/article/311129/running-vmware-workstation-as-a-server-w.html)。

## 结果标签

| 验收项 | WorkBuddy 支线结果 |
|---|---|
| WORKBUDDY_API_PASS | `NOT_RUN`（真实官方 API / OAuth 未执行） |
| Mock API contract | `PASS`（8/8） |
| WorkBuddy real client | `NOT_RUN` |
| Local synthetic handoff | `PASS`（哈希一致） |
| `cancel` / `resume` / server session | `UNSUPPORTED`（按文档真实能力边界） |
| OS isolation / NTFS ACL denial | `NOT_VERIFIED`（未改系统、未做第二身份访问拒绝试验） |

## AH-NEXT-12 交付附记（2026-11-29）

本候选及其模拟 HTTP 服务、8 个测试、合成文件交接证据随源码包放在 `contrib/workbuddy-openapi/`。它仍是独立候选，没有接入 `UnifiedAdapter` 或 Leader。模拟测试在 Windows Python 3.13.12 与 Ubuntu 22.04 WSL Python 3.10.12 均为 8/8 通过。真实 OAuth / WorkBuddy API 未调用，NTFS ACL 访问拒绝未验证，`WORKBUDDY_API_PASS=NOT_RUN`，`ISOLATION_STATUS=NOT_VERIFIED`。
