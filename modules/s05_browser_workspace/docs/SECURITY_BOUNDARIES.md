# S05 安全边界

S05 的定位是“给 AI 一个看得见的独立浏览器”，不是绕过门禁的入口。所有强制决策仍在 K06，
S05 只做展示、记录和资源编排。

## 1. 绝不碰用户浏览器

- `profiles.user_browser_profile_dirs()` 枚举 Chrome / Chrome Beta / SxS / Chromium / Edge
  系以及 Firefox / Opera 的 profile 根；`assert_not_user_profile()` 在创建任何 profile 前
  拒绝落在这些根内的路径。
- 所有浏览器用 `launchPersistentContext(<var>/workspaces/<ws>/browser_home/profiles/...)`，
  不读取 Cookie、Login Data、History，不附加到用户已有实例。
- 验收里显式比对：用户浏览器 PID 集合前后不变、用户 profile 关键文件（Cookies /
  Login Data / History / Preferences / Local State，含 `Default/` 子路径）的 mtime 与 size 不变。

## 2. 独立 profile 的证据

- 两个工作空间分别写入 `localStorage` 与 cookie，A 有值、B 读到 `(empty)`；
- `isolation_report()` 输出 `distinct`、`allInsideWorkspace`、`noneOverlapUserProfile`；
- 每个 profile 目录有自己的 `Default/Network/Cookies` 与 `Local State`。

## 3. 网络门禁：默认 local_only

`config/s05.json`：

```json
"network": {"policy": "local_only", "allowLoopback": true,
            "loopbackPorts": [8799, 8899], "allowPrivateNetwork": false,
            "resolveGuard": false, "allowedHosts": []}
```

- 只允许本机 8799（面板）与 8899（合成站点）；
- `allowPrivateNetwork=false`，私网地址不放行；
- `allowedHosts` 为空，公网主机没有显式放行；
- `resolveGuard=false` 是为了避免任何外部 DNS 查询；拦截由 K06 的 reroute/代理在**不解析**
  的情况下完成；
- 验收里页面发起 `https://example.com` 请求会被代理拦截并写 `policy_block`
  （`main_frame example.com`），证据里没有任何外部 navigation。

**请求域名不会放宽策略**：`policy.request_domain()` 只写 `domainRequests`，返回
`policyChanged:false`；要放行必须改 K06 配置层。

## 4. 上传与下载

- 上传只接受 `<ws>/browser_home/uploads` 内的文件；`policy.check_upload_path()` 用
  `is_inside` 判定（含目录穿越/符号链接处理），越界给 `PATH_NOT_AUTHORIZED`；
- 下载固定落 `<ws>/browser_home/downloads/<task>/`，归档时复制并计算 sha256；
- 演示里的上传文件由验收自己写入 uploads 根，不使用用户目录文件。

## 5. 面板本机安全

- 只绑 `127.0.0.1`，不对外监听；
- 配对 token 存 `var/run/pair.token`（0600），只通过请求头传递，不进 URL、不进页面；
- 会话 cookie `s05sid`：HttpOnly、SameSite=Strict；
- 所有 POST 要求 `X-S05-Panel: 1` + 同源 Origin；错误统一 JSON，不回显内部路径；
- CSP：`default-src 'self'`，`img-src 'self' data: blob:`（blob 仅用于实时帧），
  `script-src 'self'`，`connect-src 'self'`；
- 页面渲染统一 `textContent`，不拼 HTML。

## 6. 进程与资源

- 一个工作空间一个桥接进程；关闭时先 RPC `shutdown`，再 `taskkill /T /F` 整棵进程树；
- 关闭工作空间只关闭该 ws 的浏览器与桥接，不触碰用户浏览器；
- `scripts/stop.cmd` 只杀 `var/state/workspaces.json` 与 `var/run/panel.json` 里登记的 PID。

## 7. 演示与验收的硬约束

- 只访问 `127.0.0.1:8899` 上的合成页面；
- 不登录真实账号、不登录赛事平台；
- 0 次在线模型请求（操作由确定性脚本驱动）；
- 公网 URL 只用于“策略判定/被拦截”的负向验证，不实际连通；
- 不创建 VM、不改正式安装目录、不 push GitHub。
