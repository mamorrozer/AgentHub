# AgentHub 安装与使用指南（中文）

适用：Windows 10/11 x64，个人单机使用。
目标：不依赖维护者的私人目录、账号或登录状态，装完即可离线看 demo。

文中身份（版本 / build_id）一律以包内 `VERSION.json` 为准，不要照抄文档里的字符串；源码树当前记录为
`version = 0.6.0-preview-candidate`、`build_id = v060-r14-parallel`、`python_tested = 3.12.10`，用
`start.cmd --version` 或 `agenthub-admin.cmd status` 读到的才是你这份包的真实值。

## 0. 当前状态（先读）

**本版不能写成“全新安装已验收”。** R15 已记录一个**未关闭的阻断**：AF05 数据根初始化对 0.6.1 存在阻断，
表现在全新数据根在初始化阶段被 AF05 相关检查拒绝/中断。该问题由 **A07 独立修复中**，本文件不修改任何业务代码，
也不提供绕过手段。

因此：

- 下面第 1–6 节是**已按公开 CLI 帮助与 dry-run 核对过的设计行为与命令用法**，不是“0.6.1 全新安装通过”的证据；
- 在 A07 修复合入并重新验收之前，不要把本版部署给只能接受全新安装的用户；
- 已经装好、正在使用的旧数据根**保持原状**，不要用本版重新初始化；
- 遇到 AF05 相关拒绝时**不要**手改/删除 epoch 文件、不要清空或重建数据根、不要加参数强行跳过；
  保留 `wizard.cmd --dry-run` 与 `doctor.cmd --explain` 的输出，交给 A07。

## 1. 准备

1. 安装**官方 CPython 3.12.x**（python.org 安装包），安装时勾选 “Add python.exe to PATH”，
   终端里 `python -V` 能看到 `Python 3.12.x`。
   - 3.12 是唯一 **VERIFIED** 系列：离线 wheels 是 `cp312` / `cp311-abi3`，安装实测都在 3.12.x 上完成。
   - 3.13 是 **UNVERIFIED**：默认被拒（`E_PYTHON_UNVERIFIED`），只有显式加 `--allow-unverified-python`
     才会继续，并给出 `W_PYTHON_UNVERIFIED` 警告，此时不承诺兼容。
   - 其他版本不在支持矩阵内（`E_PYTHON_UNSUPPORTED`）。沙箱/开发工作区自带解释器、客户端内嵌解释器
     会被识别为 `WORKBUDDY_BUNDLED` / `DEVELOPER_WORKSPACE` / `AGENT_RUNTIME_BUNDLED` 并拒绝。
   - 解释器不在 PATH 或装在非标准位置时，用 `install.cmd --python "C:\Path\To\python.exe"`，
     或先设 `AGENTHUB_PYTHON` 指向它。
2. 准备两个**本地磁盘目录**：程序根（例如 `C:\Tools\AgentHub`）和数据根（例如
   `%LOCALAPPDATA%\AgentHub\data`），两者必须分开。
   - 中文和空格路径可用；不要放网络盘、只读目录或 OneDrive 实时同步目录。
   - 数据根必须是**绝对路径**，不能是盘符根（`D:\`），也不能在程序根内部。
3. 不需要管理员权限，也不改 PATH、注册表、系统服务或 ACL。

## 2. 获取代码

- GitHub 页面 **Code → Download ZIP**，解压到程序根；
- 或 `git clone <仓库地址> AgentHub`。

解压后应能看到 `install.cmd`、`start.cmd`、`agenthub-mcp.cmd`、`personal\`、`docs\` 等同级内容。

## 3. 安装

在程序根打开 cmd：

```bat
install.cmd                 :: 离线、限时、可续跑；用包内 wheels 建 .venv
install.cmd --check         :: 只读预检：解释器、路径、端口、依赖，不写任何东西
install.cmd --resume        :: 复用已有 .venv，重新离线校验锁定依赖
install.cmd --fresh         :: 忽略检查点，重建 .venv
install.cmd --timeout 300   :: 每步超时秒数（pip 至少 600）
install.cmd --with-deps     :: 额外从包索引解析依赖（需要联网）
install.cmd --python "C:\Path\python.exe"
install.cmd --allow-unverified-python   :: 显式尝试 3.13（UNVERIFIED，不承诺兼容）
install.cmd --help
```

它会做四件事：校验解释器是否在支持矩阵内、在程序根建私有 `.venv`、清洗 `pyvenv.cfg` 里的构建机路径
（目录可整体复制）、从随包 `wheels\` 离线安装锁定的 `cryptography` / `cffi` / `pycparser`。

重建环境：先 `stop.cmd`，再 `install.cmd --fresh`。重装时旧 `.venv` 不会被直接删掉，而是改名成
`.venv.previous-<时间戳>` 隔离，确认新环境可用后再自行删除。

## 4. 程序根、数据根与首次配置

### 4.1 两个根的分工

| 根 | 内容 | 运行期写入 |
| --- | --- | --- |
| 程序根（`AGENTHUB_ROOT`） | 代码、`wheels\`、`docs\`、`.venv` | 只写 `.venv` 和 `config\` 下少量记录文件（如 `data_root.json`、`panel_port.json`）；升级会整体覆盖，所以不要往里放数据 |
| 数据根（`AGENTHUB_DATA_DIR`） | 项目、任务账本、运行状态、日志、审计、并行 run 报告 | 只写这里 |

数据根只有一个声明来源，按优先级：

1. 环境变量 `AGENTHUB_DATA_DIR`（绝对路径）；
2. 程序根内 `config\data_root.json`（由 `wizard.cmd` 写入）。

两者同时存在时必须指向同一目录，否则拒绝启动。**没有隐式回落**：缺省、相对路径、盘符根、位于程序根内部、
版本身份冲突，全部是带稳定错误码的拒绝，而不是猜一个目录：

| 错误码 | 含义 |
| --- | --- |
| `DATA_ROOT_UNSET` | 既没有环境变量也没有 `config\data_root.json` |
| `DATA_ROOT_NOT_DIR` | 声明的路径不是目录 |
| `DATA_ROOT_INSIDE_APP` | 数据根落在程序根内部（升级会覆盖用户数据） |
| `DATA_ROOT_TOO_BROAD` | 数据根是盘符根 |
| `DATA_ROOT_VERSION_CONFLICT` | 数据根属于别的版本/build（`dev`/`preview` 下可用 `AGENTHUB_DATA_ROOT_ALLOW_DRIFT=1` 容忍 build 漂移，`release` 不允许） |
| `DATA_ROOT_CONFIG_INVALID` | `config\data_root.json` 无法解析或 schema 不符 |

数据根也不要指向另一个安装目录（里面有自己的 `VERSION.json`），会被判为身份冲突。

### 4.2 首次配置

```bat
wizard.cmd --client local --mode offline --data-root "%LOCALAPPDATA%\AgentHub\data" --yes
doctor.cmd
```

- `--mode offline` 是默认值：只有本地执行器，不请求在线模型。
- 向导会先打印安装路径、解释器、数据根类别、端口和客户端原因，最后才写 `config.json`、
  `config\data_root.json` 与 `config\panel_port.json`；不写任何凭据。
- 全新空数据根会创建 AF05 数据纪元与授权纪元并回读校验；已有数据但缺授权纪元会返回
  `DATA_ROOT_MIGRATION_REQUIRED`，**不会自动迁移或清空**（见 4.2.2 的实测行为）。
- 改端口用 `wizard.cmd --port 8781`（写入 `config\panel_port.json`）；只想看不动手用 `--dry-run`；
  换到一个**全新的空数据根**用 `--allow-data-root-change`（旧数据不迁移）。
- 向导卡片会显示端口归属（`FREE` / `ADJACENT_INSTANCE` / `FOREIGN_APP` 等）并给备选端口，但**向导阶段不因端口冲突中断**；
  真正阻断发生在 `start.cmd`（见第 6 节）。

#### 4.2.1 两个 `wizard` 入口不要混用

| 入口 | 实际实现 | 参数 | 用途 |
| --- | --- | --- | --- |
| **根目录 `wizard.cmd`**（本文默认） | `-m agenthub_onboarding … wizard`，AF04 首启向导层 | `--client` `--mode` `--workspace` `--data-root` `--port` `--yes` `--dry-run` `--force` `--allow-data-root-change` `--python` `--json` | 当前首启配置：展示卡片、记录数据根与端口、写 `config.json` |
| `scripts\wizard.cmd` | `-m agenthub_install.cli wizard`（v0.4.x 遗留安装向导） | 只有 `--root` `--client` `--mode` `--workspace` `--data-root` `--force-data-root` `--keep-data-root` `--force` | 历史流程；写同一个 `config.json`，但**没有** `--yes`/`--port`/`--allow-data-root-change`/`--dry-run` |

已验证结论：把 `--yes`、`--port`、`--allow-data-root-change` 传给 `scripts\wizard.cmd` 会被 argparse 拒绝
（`unrecognized arguments`，退出码 2）。所以本文出现的 `--yes` / `--port` / `--force` / `--allow-data-root-change`
**都属于根目录 `wizard.cmd`**，不要换成 `scripts\wizard.cmd` 执行。

根入口 `wizard.cmd --help` 的原文要点（实测）：`--yes` = 非交互接受卡片显示的默认值；`--port` = 记录控制台端口；
`--dry-run` = 只显示卡片与将写入的内容、不写任何文件；`--allow-data-root-change` = 允许换到一个**新的空**数据根，
旧数据永不迁移。

#### 4.2.2 `--force --yes` 的真实行为与安全边界

`--force --yes` 不是一个“更保险的重试”，而是**立即写配置**：

- 实测（`--client local --mode offline --data-root <目标> --yes --force`）：直接写 `config.json` 与
  `config\data_root.json`，并记录端口；同时返回数据根回执（`schema = agenthub.data-root-selection/1`）。
- 它**不做数据迁移**，也不清空数据根：在一个只放了普通文件的非空数据根上实测，命令以退出码 1 结束并打印
  `[STOP] DATA_ROOT_MIGRATION_REQUIRED  Existing data was preserved.`，用户文件仍在原处。
- 注意副作用：即使随后因 `DATA_ROOT_MIGRATION_REQUIRED` 中断，`config.json` / `config\data_root.json`
  也已经写入并指向该数据根。要继续就必须先按 4.4 完成 inspect → preflight → apply → verify；
  想放弃则删除这两个文件（或改指一个全新空根），**不要**用 `--force` 反复重试。
- 只想要预览就用 `--dry-run`（实测：打印“将写入”卡片后输出 `[DRY-RUN] 未写入任何文件。`，退出码 0）。
- `--yes` 只是“接受卡片上的默认值”，不绕过任何数据安全检查；`--allow-data-root-change` 也只在目标根是**空目录**时才有意义。

`doctor.cmd` 输出纯 JSON（进度横幅在 stderr），重点看：

- `status: PASS`：必检项通过；
- `cryptography` / `cffi` / `pycparser` 由离线 wheels 提供，报缺就先 `install.cmd --resume` 并看安装日志；
  `engine_cli` 和未安装的客户端会显示为可选缺项；
- 客户端状态 `UNKNOWN` 是正常现象：没有证据时不编造。

需要排查细节时：`doctor.cmd --explain`（每条失败给出错误码、归属和确切修法）、`doctor.cmd --copy`
（生成脱敏诊断包）、`doctor.cmd --json`（机器可读）。保存结果用 `doctor.cmd > doctor.json`。

### 4.3 运行时体检 `runtime_doctor.cmd`

`doctor.cmd` 查的是安装与首启；`runtime_doctor.cmd` 查的是**版本事实与运行时绑定**（`VERSION.json` 身份、
源码摘要、解释器、组件解析位置、绑定配置、runtime selector）。它的正确调用方式是：

```bat
:: 1) 先让数据根可见（脚本自身不会猜目录）
set "AGENTHUB_DATA_DIR=%LOCALAPPDATA%\AgentHub\data"

:: 2) 文本模式（默认）
runtime_doctor.cmd

:: 3) 机器可读 + 落盘
runtime_doctor.cmd --json --output "%TEMP%\agenthub-runtime-doctor.json"

:: 4) 严格模式：WARN 也算失败
runtime_doctor.cmd --strict

:: 5) 跳过某些扫描
runtime_doctor.cmd --json --no-bindings --no-selector
```

- 没有声明数据根时它**直接拒绝**：

  ```text
  [REFUSED] AGENTHUB_DATA_DIR is not configured. Run wizard.cmd --data-root <absolute path>.
  ```

  退出码 `9`。这是设计行为，不是故障。
- 退出码：`0` 通过（可能有 WARN）；`2` 存在 `FAIL`（或 `--strict` 下有 WARN）；`9` 数据根未声明。
- 它等价于 `.venv\Scripts\python.exe -m agenthub_runtime doctor`，也可以用 `agenthub-admin.cmd runtime-doctor`。
- 典型 WARN 是“源码摘要与构建记录不一致”“与构建期 Python 不一致”——`preview` 渠道下出现不代表包坏了，
  但 `release` 渠道下源码摘要不一致会被判 `FAIL`。

### 4.4 已有数据根迁移

仅在你确认要沿用这个数据根时执行。先 `stop.cmd`，并核对下面的 `DATA_ROOT` 与 `config\data_root.json`
或 `AGENTHUB_DATA_DIR` 完全一致。`TARGET_BUILD` 必须填**包内 `VERSION.json` 的 `build_id`**
（用 `start.cmd --version` 读取），不要照抄示例。

```bat
:: 在 AgentHub 程序根的 cmd 中运行
set "DATA_ROOT=%LOCALAPPDATA%\AgentHub\data"
set "TARGET_BUILD=<VERSION.json 里的 build_id>"
set "AGENTHUB_DATA_DIR=%DATA_ROOT%"
set "PYTHONPATH=%CD%\tools\af05_migration"
.venv\Scripts\python.exe -m ahmig.cli inspect --data-root "%DATA_ROOT%" --app-root "%CD%" --json --out "%TEMP%\agenthub-af05-inspect.json"
.venv\Scripts\python.exe -m ahmig.cli preflight --data-root "%DATA_ROOT%" --app-root "%CD%" --assume-stopped --json --out "%TEMP%\agenthub-af05-preflight.json"
```

打开两个 JSON 检查 `ok`、目标版本、拒绝项、所需空间与快照目录。预检未通过或快照位置/空间不合适就停下，
保留原数据。确认服务已停止、计划可接受后再执行：

```bat
.venv\Scripts\python.exe -m ahmig.cli apply --data-root "%DATA_ROOT%" --app-root "%CD%" --assume-stopped --on-failure stop --target-build "%TARGET_BUILD%" --json --out "%TEMP%\agenthub-af05-apply.json"
.venv\Scripts\python.exe -m ahmig.cli verify --data-root "%DATA_ROOT%" --app-root "%CD%" --json --out "%TEMP%\agenthub-af05-verify.json"
wizard.cmd --client local --mode offline --data-root "%DATA_ROOT%" --force --yes
```

`apply` 会按预检计划先建快照并核验；`verify.json` 里 `ok: true` 之后才能重跑向导。任何一步拒绝或报错，
都不要删除、手改数据根或 epoch 文件，保留快照与输出用于判断恢复。

上面的最后一条是根目录 `wizard.cmd` 的 `--force --yes`：它会在通过数据根检查时立即写 `config.json` 与
`config\data_root.json`。所以**必须**在 `verify.json` 已经 `ok: true` 之后再执行；如果在数据根尚未迁移成功时执行，
它会以 `DATA_ROOT_MIGRATION_REQUIRED`（退出码 1）停下、数据保持不动，但配置已指向该数据根——此时先回到
inspect/preflight 补完迁移，不要反复加 `--force` 重试，也不要换成 `scripts\wizard.cmd`。

## 5. 三分钟离线 Demo

```bat
run_demo.cmd
```

预期：输出 8 段流程（计划、执行、测试、修复、产物、验收等），最后给出面板地址，退出码 0。
demo 使用 fixture 项目，不需要豆包/Codex/Antigravity 账号，也不消耗任何模型额度。
demo 可能占用默认端口启动面板，看完执行 `stop.cmd`。

## 6. 启动、面板与端口

```bat
start.cmd                      :: 默认 8765，然后打印状态卡
start.cmd --port 8781          :: 本次换端口
start.cmd --no-browser         :: 不自动开浏览器
start.cmd --status             :: 版本 / build / 数据根 / 运行实例
start.cmd --check              :: 只读预检（解释器、数据根、端口归属）
start.cmd --diagnose           :: 脱敏诊断包
stop.cmd                       :: 只停本程序根的实例
stop.cmd --status              :: 只看有没有活实例，不杀
```

面板只监听 `127.0.0.1`。端口取值优先级：`AGENTHUB_PANEL_PORT` > `<程序根>\config\panel_port.json` > `8765`。

`start.cmd` 在真正启动前会跑一次**端口归属判定**（`netstat` + 进程命令行，不猜、不杀），结论与退出码：

| 结论 | 含义 | 行为 |
| --- | --- | --- |
| `FREE` | 端口空闲 | 继续启动 |
| `SELF_ROOT` 且健康 | 就是本程序根的面板 | 退 6，视为“已在运行”，不重复启动 |
| `SELF_ROOT` 但不健康 | 上次残留或正在启动 | 退 7，提示先 `stop.cmd` 再 `start.cmd` |
| `ADJACENT_INSTANCE` | 被**另一个 AgentHub 安装**占用 | 退 5，给出 `E_PORT_ADJACENT_INSTANCE` 与备选端口 |
| `FOREIGN_APP` | 被其他程序占用 | 退 5，给出 `E_PORT_FOREIGN_APP`，不代为结束 |

首次打开建议顺序：**概览**（写目标 → 预览计划 → 在“对话与计划”确认）→ **运行**（进度、异常、尝试次数）→
**资源与配置**（模式预算、客户端状态、并行集成）→ 需要手改依赖时再去 **高级 DAG**。

### 6.1 多版本并存时的端口冲突

不同版本是**各自独立的程序根 + 各自独立的数据根**，但默认都想用 `8765`。处理原则：

1. **不要结束别人的进程。** AgentHub 的所有脚本都不会跨安装杀进程；`stop.cmd` 只在
   “命令行指向本程序根的 `app\server\l05_server.py`、端口一致、pid 记录吻合”时才停，遇到相邻安装或外来程序
   返回 6（`E_FOREIGN_LISTENER`）并保持原样。
2. **想让旧版本让位**：到那个安装目录里执行它自己的 `stop.cmd`（它只停它自己）。
3. **想让当前版本换端口**（推荐做法，不动别人）：

   ```bat
   start.cmd --port 8781                      :: 仅本次
   wizard.cmd --port 8781                     :: 写入 config\panel_port.json，之后 start.cmd 默认用它
   set AGENTHUB_PANEL_PORT=8781 && start.cmd  :: 临时环境变量，优先级最高
   ```

4. **排查归属**：`start.cmd --check` 会打印端口当前归属、占用 pid 与建议备选端口（从当前端口往上找第一个空闲）。

### 6.2 人工审批与任务执行

审批必须在真实交互式 Windows 终端完成：

```bat
agenthub-admin.cmd task-scan
agenthub-admin.cmd task-approve <task-id>
agenthub-admin.cmd task-run <task-id>
agenthub-admin.cmd task-result <task-id>
```

`task-approve` 会显示任务、工程、目标、权限、内容摘要、审批有效期和确认短语，由操作者本人逐字输入。
网页请求、重定向、管道输入或测试模式都不能代替这一步（网页端 `POST /api/v040/*` 一律 410）。
草稿或审批过期、任务内容改变时必须重新扫描并审批。获准执行的 Local 工作流只运行本地支持的固定模板；
在线模型、生产 Worker 和系统级隔离不由此获得资格。TTY 检查用于防止误操作，不是抵御同一账户任意代码的安全边界。

## 7. 接入 AI 客户端（MCP）

本版有**两个互不相同的 MCP 入口**，不要混为一谈：

| 入口 | 服务名（`SERVER_INFO`） | 工具面 | 用途 |
| --- | --- | --- | --- |
| `agenthub-mcp.cmd` | `agenthub-mcp` | **9 个** `ah_*` 工具 | 当前 Worker/编排面：状态、授权判定、本地检查、审查、派单、并行派单、工作流、任务状态 |
| `personal\controller\mcp_server.py` | `agenthub-controller-mcp` | **21 个** `agenthub_*` 工具（`AGENTHUB_MCP_PROFILE=readonly` 时 **13 个**） | 旧 Controller 面：项目/任务/会话/产物/交接等，参数与授权模型都不同 |

所以“9 个工具”只是 **Worker MCP** 的数量，不是全产品 MCP 工具总数。两套可以同时挂到同一个客户端，
但工具名、语义、授权要求各自独立；`MCP_GUIDE.md` 只讲第一套。

Worker MCP 的接法：

```bat
set "AGENTHUB_DATA_DIR=%LOCALAPPDATA%\AgentHub\data"
agenthub-mcp.cmd
```

客户端配置里把 `command` 指向 `agenthub-mcp.cmd` 并传同一个 `AGENTHUB_DATA_DIR` 即可。
接入前必须先有可用数据根；否则 `ah_status` 会返回 `host_trust.ok=false, code=DATA_ROOT_MISSING`。

要点：

- 默认离线、预算 0；真实模型执行需要业主在真实终端一次性配置 Host Trust、钉扎与信任根/租约
  （`provider-setup.cmd quickstart` / `trust-root add`），否则一律 `BLOCKED` 并给出 `owner_action_command`。
- 信任根之外、路径逃逸、未放行模型、超每日额度、远端推送等一律落到 Tier 2，要求真实 TTY 审批。
- **“0-Token”只表示 AgentHub 这条本地路径不发模型请求**（返回 `model_requests: 0`），
  不代表上层 AI 客户端那一轮不消耗 Token。
- 每个客户端都需要**你自己的官方账号/订阅/许可**；本仓库不含任何账号、Cookie、Token 或登录态。
  额度不足会显示具体原因（例如 `QUOTA_BLOCKED`），不会自动购买。

Antigravity 需要本机安装并登录官方 CLI；也可用 `AGENTHUB_AGY_EXE` 指向可执行文件，仓库不分发该二进制。

## 8. 更新

1. `stop.cmd`；
2. 备份数据根（`%AGENTHUB_DATA_DIR%`，含项目与账本）；
3. 用新版本覆盖程序根文件（不要覆盖数据根，也不要把数据放进程序根）；
4. `install.cmd`（旧 `.venv` 自动隔离为 `.venv.previous-<时间戳>`）；
5. `wizard.cmd --data-root <同一数据根>`，`doctor.cmd` 确认 `status: PASS`，再 `start.cmd`。

跨版本沿用旧数据根前，按 4.4 走一遍 inspect → preflight → apply → verify。

## 9. 卸载

```bat
uninstall.cmd
```

需要依次输入 `REMOVE` 和 `YES`。它只删除 `.venv\` 与 `scripts\state\`。数据根、项目数据、demo 结果都会保留；
确认不再需要后手动删除整个目录。

## 10. 常见错误

| 错误 | 原因 | 处理 |
| --- | --- | --- |
| `E_PYTHON_MISSING` | PATH 里没有 python | 安装官方 CPython 3.12.x 并勾选 Add to PATH，重开 cmd；或用 `--python` 指定 |
| `E_PYTHON_UNVERIFIED` | 解释器是 3.13（未验证） | 换 3.12.x；确要尝试加 `--allow-unverified-python`，结果不作兼容承诺 |
| `E_PYTHON_UNSUPPORTED` | 其他版本或沙箱内嵌解释器 | 用 python.org 的 3.12.x，不要复用别人的 `.venv` |
| `E_VENV_FAILED` / `E_VENV_PERMISSION` | 目录受管、网络盘、权限不足 | 换到本地可写目录后 `install.cmd --resume` |
| `E_DEPS_WHEEL_INCOMPATIBLE` | wheels 与解释器不匹配（wheels 只覆盖 3.12） | 用官方 3.12.x 重装 |
| `start.cmd` 返回 3 | 状态信息不可得，或数据根引导步骤失败（`E_BOOTSTRAP`） | 看 `start.cmd --status`；引导失败先 `doctor.cmd --explain` |
| `start.cmd` 返回 4 | 控制台进程没起来（端口/依赖/残留监听） | 按提示换端口、`stop.cmd` 或 `install.cmd --resume`；日志在 `<数据根>\l05_ctl\l05.log` |
| `start.cmd` 返回 5 | 端口被相邻安装或外来程序占用 | 让对方 `stop.cmd`，或本实例 `--port 8781`；不要杀别人的进程 |
| `start.cmd` 返回 6 | 本程序根的控制台已在运行 | 直接访问该端口；要重启用 `stop.cmd` 再 `start.cmd` |
| `start.cmd` 返回 7 | 端口上的残留监听未通过健康检查 | 先 `stop.cmd` 再 `start.cmd`；仍失败看 `diagnose.cmd` |
| `[STOP] E_DATA_ROOT_UNSET` | 没声明数据根 | `wizard.cmd --data-root <绝对路径>` |
| `[STOP] DATA_ROOT_MIGRATION_REQUIRED`（退出 1） | 数据根已有数据但缺 AF05 授权纪元；建库前会先写 `config.json` 与 `config\data_root.json` | 按 4.4 走完 inspect → preflight → apply → verify 再重跑向导；不要用 `--force` 反复重试，也不要清空数据根 |
| AF05 数据根初始化被拒（R15 阻断，未关闭） | 0.6.1 上 AF05 初始化存在已知阻断，修复由 A07 进行中 | 不要绕过、不要手改 epoch；保留 `wizard.cmd --dry-run` 与 `doctor.cmd --explain` 输出上报，等修复后再验收 |
| `runtime_doctor.cmd` 退出 9 | 未声明数据根 | 设 `AGENTHUB_DATA_DIR` 或跑 `wizard.cmd` |
| 资源页大量 `UNKNOWN` | 客户端未提供版本/额度 | 正常；看 `doctor.cmd` 的必检项 |
| `agy` 相关失败 | 未安装/未登录官方 CLI | 安装登录，或设 `AGENTHUB_AGY_EXE` |

## 11. 隐私与边界

- 面板只监听 `127.0.0.1`，不对外网开放；
- 程序根只读：运行期写入只发生在数据根和 `.venv`、`config\` 下少量记录文件；
- 项目状态与产物都在数据根与项目自己的 `.agent*` 目录内；卸载不删数据；
- 默认离线，人工审批不可绕过，信任根必须业主签发，额度不自动购买，不推送远端；
- 这是个人单机工具，不是企业多租户隔离平台；
- 许可证以仓库 `LICENSE` 为准，未经许可不要再分发。