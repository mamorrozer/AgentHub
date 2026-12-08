# AgentHub 安装与使用指南（中文）

适用：Windows 10/11 x64，个人单机使用。
目标：不依赖维护者的私人目录、账号或登录状态，装完即可看离线 demo。

## 1. 准备

1. 安装 **Python 3.12**（当前离线包唯一实测系列；3.13 未验证、默认拒绝），安装时勾选
   “Add python.exe to PATH”；在终端执行 `python -V` 能看到版本号。
2. 准备一个 **本地磁盘目录**（例如 `C:\Tools\AgentHub`）。
   中文和空格路径已实测可用；不要放在网络盘、只读目录或 OneDrive 实时同步目录。
3. 不需要管理员权限，也不会修改 PATH、注册表、系统服务或 ACL。

## 2. 获取代码

任选一种：

- GitHub 页面 **Code → Download ZIP**，解压到上面的目录；
- 或 `git clone <仓库地址> AgentHub`。

解压后应能看到 `install.cmd`、`start.cmd`、`personal\`、`docs\` 等同级内容。

## 3. 安装

在解压目录打开命令提示符（cmd）：

```bat
install.cmd
```

它会：

1. 检查 Python 版本（要求官方 CPython 3.12）；
2. 在本目录创建私有 `.venv`（不需要联网、不需要管理员）；
3. 清洗 `pyvenv.cfg` 中的构建机路径，保证目录可整体复制；
4. 从随包 `wheels/` 离线安装固定的 `cryptography`、`cffi`、`pycparser` 依赖；
5. 如确实需要解析额外的可选依赖，才使用联网安装：

```bat
install.cmd --with-deps
```

重建环境：

```bat
stop.cmd
:: 把 .venv 改名或删除后重跑；安装脚本也会自动隔离旧 venv
install.cmd
```

## 4. 首次配置与自检

```bat
wizard.cmd --client local --mode offline --data-root "%LOCALAPPDATA%\AgentHub\preview-data" --yes
doctor.cmd
```

向导会生成 `config.json` 并创建相对工作区，不写任何凭据。`doctor.cmd`
输出是纯 JSON（进度横幅写到 stderr）。重点看：

- `status: PASS`：必检项通过；
- `cryptography`、`cffi`、`pycparser` 由离线 wheels 提供；若 doctor 报这些依赖缺失，先重跑 `install.cmd` 并检查安装日志。`engine_cli` 和未安装的客户端可显示为可选缺项；
- 客户端状态为 `UNKNOWN` 是正常现象：没有证据时不编造。

如需保存结果：`doctor.cmd > doctor.json`（JSON 在 stdout）。

向导对全新的空数据根会创建 AF05 数据纪元与授权纪元，并在完成后校验。若所选目录已有数据但缺少授权纪元，会返回 `DATA_ROOT_MIGRATION_REQUIRED`；已有数据不会被自动迁移或清空。

### 已有数据根迁移

仅在你确认要沿用这个数据根时执行。先停止正在运行的 AgentHub，并核对下面的 `DATA_ROOT` 与当前 `config\data_root.json` 或 `AGENTHUB_DATA_DIR` 指向完全一致。以下命令适用于随包 Windows 安装；本候选的构建标识为 `v042-20261208-final-acceptance-r15`。

```bat
:: 在 AgentHub 产品目录的 cmd 中运行
set "DATA_ROOT=%LOCALAPPDATA%\AgentHub\preview-data"
set "AGENTHUB_DATA_DIR=%DATA_ROOT%"
set "PYTHONPATH=%CD%\tools\af05_migration"
.venv\Scripts\python.exe -m ahmig.cli inspect --data-root "%DATA_ROOT%" --app-root "%CD%" --json --out "%TEMP%\agenthub-af05-inspect.json"
.venv\Scripts\python.exe -m ahmig.cli preflight --data-root "%DATA_ROOT%" --app-root "%CD%" --assume-stopped --json --out "%TEMP%\agenthub-af05-preflight.json"
```

先打开并检查两个 JSON 的 `ok`、目标版本、拒绝项、所需空间和快照目录。若预检未通过或快照位置/空间不合适，停止并保留原数据。确认服务已停止且计划可接受后，再运行：

```bat
.venv\Scripts\python.exe -m ahmig.cli apply --data-root "%DATA_ROOT%" --app-root "%CD%" --assume-stopped --on-failure stop --target-build "v042-20261208-final-acceptance-r15" --json --out "%TEMP%\agenthub-af05-apply.json"
.venv\Scripts\python.exe -m ahmig.cli verify --data-root "%DATA_ROOT%" --app-root "%CD%" --json --out "%TEMP%\agenthub-af05-verify.json"
wizard.cmd --client local --mode offline --data-root "%DATA_ROOT%" --force --yes
```

`apply` 会先按预检计划创建并核验快照；完成后必须确认 `verify.json` 中 `ok` 为 `true`，再重跑向导。向导只在 verify 成功后更新当前构建元数据。任一步返回拒绝或错误时，不要删除、手改数据根或 epoch 文件；保留快照和输出供恢复判断。

## 5. 三分钟离线 Demo

```bat
run_demo.cmd
```

预期：命令行依次输出 8 段流程（计划、执行、测试、修复、产物、验收等），
最后给出面板地址；退出码 0。demo 可能会在默认端口启动面板，
看完后执行 `stop.cmd` 关闭。

demo 使用 fixture 项目，不需要豆包/Codex/Antigravity 账号，也不消耗额度。

## 6. 启动与使用面板

```bat
start.cmd
```

- 默认地址：`http://127.0.0.1:8765`；只监听本机。
- 改端口：

```bat
set AGENTHUB_PANEL_PORT=8781
start.cmd
```

- 停止：

```bat
stop.cmd
```

首次打开建议顺序：

1. **概览**：在“开始一个任务”里写目标 → “预览计划” → 在“对话与计划”确认后应用；
2. **运行**：看进度、异常、尝试次数与任务明细；
3. **资源与配置**：看当前模式的预算、客户端状态、并行集成状态；
4. 需要手改依赖时再去“高级 DAG”。

### 导入已有工程

右上角“导入工程”：

- **复制到 projects/（推荐）**：原目录不改动；
- **就地初始化**：会在原目录写 `.agenthub_personal/`，请先备份。

### 人工审批与任务执行

审批必须在真实交互式 Windows 终端完成：

```bat
agenthub-admin.cmd task-scan
agenthub-admin.cmd task-approve <task-id>
agenthub-admin.cmd task-run <task-id>
agenthub-admin.cmd task-result <task-id>
```

`task-approve` 会显示任务、工程、目标、权限、内容摘要、审批有效期和确认短语。逐项核对后，由操作者本人逐字输入短语；网页请求、重定向、管道输入或测试模式不能代替此步骤。草稿或审批过期、任务内容改变时必须重新扫描并审批。获准执行的 Local 工作流只运行本地支持的固定模板；在线模型、生产 Worker 和系统级隔离不由此获得资格。TTY 检查用于防止误操作，不是抵御同一账户任意代码的安全边界。

### 产物与测试

- “产物与测试”页可以预览文本产物；
- `run_tests.cmd` 会跑本地单元测试并把日志写到 `scripts\state\tests.log`；
- 真实执行会按执行模式决定是否调用模型；先确认客户端与额度。

## 7. 接入自己的 AI 客户端

- 每个客户端都需要**你自己的官方账号/订阅/许可**；
- 本仓库不包含任何账号、Cookie、Token 或登录态；
- 客户端状态以面板“资源与配置”与 `doctor.cmd` 为准，`UNKNOWN` 不代表可用；
- 不自动购买额度；额度不足会显示具体原因（例如 `QUOTA_BLOCKED`）。

Antigravity 需要本机安装并登录官方 CLI；也可以用环境变量
`AGENTHUB_AGY_EXE` 指向可执行文件。仓库不分发该二进制。

## 8. 更新

1. `stop.cmd`；
2. 备份你的项目目录（`projects\`）与需要保留的 `scripts\state\`；
3. 用新版本代码覆盖程序文件（不要覆盖 `projects\`）；
4. 执行 `install.cmd`（脚本会自动隔离旧 venv）；
5. `wizard.cmd` 重新生成配置，`doctor.cmd` 确认 `status: PASS`，再 `start.cmd`。

## 9. 卸载

```bat
uninstall.cmd
```

需要依次输入 `REMOVE` 和 `YES`。它**只删除**：

- `.venv\`
- `scripts\state\`

项目数据、demo 结果和其他文件都会保留。确认不再需要后，手动删除整个目录即可。

## 10. 常见错误

| 错误 | 原因 | 处理 |
| --- | --- | --- |
| `Python 3.10+ not found` | PATH 中没有 python，或版本过低 | 安装 Python 3.12 并勾选 Add to PATH，重开 cmd |
| `python -m venv failed` | 目录受管/网络盘/权限不足 | 换到本地可写目录后重试 |
| `start.cmd` 返回 3 | 端口被占用 | 改 `AGENTHUB_PANEL_PORT`；不要杀别的安装的面板 |
| `Port ... is not the AgentHub panel` | 端口上是另一个程序 | 换端口，不要强行结束 |
| demo 提示面板未能启动 | 端口冲突，但离线内容不受影响 | 用 `run_demo.cmd` 仍可完成；或换端口再 `start.cmd` |
| 资源页大量 `UNKNOWN` | 客户端未提供版本/额度 | 正常；看 `doctor.cmd` 的必检项 |
| `agy` 相关失败 | 未安装/未登录官方 CLI | 安装登录，或设置 `AGENTHUB_AGY_EXE` |

## 11. 隐私与边界

- 面板只监听 `127.0.0.1`，不对外网开放；
- 项目状态、产物、日志都在项目自己的 `.agenthub_personal/` 与运行目录内；
- 卸载不会删除项目数据；
- 这是个人单机工具，不是企业多租户隔离平台；
- 许可证待定（LICENSE TBD），未经许可不要再分发。
