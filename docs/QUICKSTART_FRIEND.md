# 给朋友的最短使用说明（AgentHub v0.4.2-preview）

目标：在自己的 Windows 10/11 电脑上，把一个解压出来的 AgentHub 跑起来。不需要开发机目录、不需要别人的账号、不需要 AI 客户端。

## 你需要准备

1. Windows 10/11 x64，至少 2 GB 空闲磁盘。
2. 官方 Python **3.12**（唯一实测系列；3.13 未验证）：<https://www.python.org/downloads/windows/>，安装时勾选 **Add python.exe to PATH**。不需要管理员权限。
3. 把发行包解压到任意可写目录，例如 `D:\Tools\AgentHub`，并另选一个独立的**外部数据目录**（例如 `D:\Tools\AgentHub_Data`）。**中文、空格、非 C 盘都可以。**

不要做：不要复制别人的 `.venv`，不要把 WorkBuddy / 豆包 / 任何沙箱里的 Python 指给安装器，发布包里也没有任何人的登录态。

## 四步启动

在 AgentHub 根目录打开 cmd，依次执行：

```bat
install.cmd
wizard.cmd
start.cmd
```

（可选）只有本机有多个 Python 且自动选择不对时才需要：

```bat
install.cmd --python "<Python 安装目录>\python.exe"
```

### 每一步应该看到什么

| 步骤 | 正常输出 | 说明 |
| --- | --- | --- |
| `install.cmd` | `[1/5] Base Python: ...` → `Python 3.12.x` → `[DONE] AgentHub installed` | 只用官方 Python 建独立 `.venv`；自动跳过 WorkBuddy/豆包沙箱/开发机解释器 |
| `wizard.cmd` | 设置外部数据目录并回车（默认 `local` / `offline`）→ `[DONE]` | 只写 `config/data_root.json` 和 `first_run.receipt.json`，**不写任何凭据** |
| `start.cmd` | `[首次启动] 已初始化 v030-demo` → `[OK] Panel: http://127.0.0.1:8765` | 第一次启动自动注册 S03 合成示例项目 `v030-demo`，不需要手工初始化 |

浏览器打开 `http://127.0.0.1:8765`，左侧能看到 `v030-demo` 示例项目；点进去就是完整工作台，也可通过顶部导航进入 `/projects`、`/task_center.html`、`/testing.html`、`/devops.html`。停止用 `stop.cmd`，自检用 `doctor.cmd`（`"status": "PASS"` 即基础可用），离线演示用 `run_demo.cmd`。

## 只用本地 / 只用 Codex

- **只用 Local（建议先这样验证）**：`wizard.cmd` 里 client 直接回车（默认 `local`），mode 回车（默认 `offline`）。不需要任何账号，安装、demo、面板都能跑。
- **只用 Codex**：先用自己的官方 Codex CLI 登录，然后 `wizard.cmd --client codex --mode offline`。离线配置只启用 Local；要真正派发再把 `config/worker_policy.json` 的 `codex.enabled` 设为 `true`、填写你确认的 `subscription_status`，并确认 `config/quota_policy.json` 的 `codex.execute` 次数。订阅过期也能安装和离线使用，在线调用会 fail-closed。
- **没有装 Codex / 没有 AI 客户端**：保持默认 local 即可，不影响任何离线功能；`doctor.cmd` 里 Codex/agy/豆包只会出现在 `optional_blocked`。

## 出问题怎么办

先跑 `doctor.cmd`，把 JSON 里的 `status` 和失败项发出来，再对照下表：

| 现象 | 可执行解法 |
| --- | --- |
| `No usable official Python (3.12+) found` | 装 Python 3.12 并勾选 Add to PATH；或 `install.cmd --python "<Python 安装目录>\python.exe"` |
| `--python is not a usable official interpreter` | 路径写错，或指向了 WorkBuddy/沙箱解释器；换成 `...\Programs\Python\Python312\python.exe` |
| `.venv is missing. Run install.cmd first` | 还没装或 `.venv` 被删；重新 `install.cmd`（会隔离旧环境后重建） |
| `Port 8765 is already in use ... refusing` | 换端口：`set AGENTHUB_PANEL_PORT=8781` 再 `start.cmd`；不要杀不认识的进程 |
| 面板打不开 | 看 `scripts\state\panel.log`；先 `stop.cmd` 再 `start.cmd`；仍失败跑 `doctor.cmd` |
| `CONFIG_EXISTS` | `config.json` 已存在；需要覆盖时 `wizard.cmd --force` |
| pip 安装失败（`--with-deps`） | 离线面板和 Local 不受影响；网络可用后重跑，或设置 `AGENTHUB_PIP_INDEX` 镜像 |
| Python 的 `Lib` 被安全软件锁成拒绝访问 | 先看拦截记录、核对官方 SHA-256；确认是 ACL 问题后，用管理员终端执行 `icacls "<Python>\Lib" /reset /T`，不要关实时防护 |

## 卸载

```bat
stop.cmd
uninstall.cmd
```

`uninstall.cmd` 会二次确认，只删除 `.venv`、`.venv.previous-*`、`scripts\state`。**`config.json`、`projects\`、`demo\` 和你自己放进来的文件都会保留**。如果设置过 `AGENTHUB_DATA_DIR` 或 `runtime.conf.json`，那个数据目录需要你自己备份后处理。

## 一句话原则

用你自己的官方 Python 建自己的 `.venv`；用自己的账号登录；发行包只带代码和合成示例，不带任何人的环境和凭据。
