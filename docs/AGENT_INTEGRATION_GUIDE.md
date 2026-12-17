# AgentHub Agent 接入指南（v0.6.1-preview）

> **源码接入**　客户端的 command 请指向 `<AGENTHUB_ROOT>/scripts/bin/agenthub-mcp.cmd`。从旧源码升级时需更新这一项。Windows 发布包仍提供根目录入口。工具清单以当前服务的 `tools/list` 为准，下文为早期预览版本记录。

本指南面向希望让主 AI Agent（Antigravity / Claude Code / Cursor / Codex 等）低门槛调用 AgentHub，发起受控任务执行或跨模型代码审查的开发者。

> 本文按 `785e6d8` 源码与 R15 安装实测核对，只描述现状：**Worker MCP `agenthub-mcp` 暴露 9 个工具，Controller MCP `agenthub-controller-mcp` 暴露 21 个工具**。这是两个独立服务，工具数量与职责不能互相套用。

---

## 1. 两个 MCP 服务：定位与入口

| 项目 | Worker MCP | Controller MCP |
| --- | --- | --- |
| `initialize` 返回的 `serverInfo.name` | `agenthub-mcp` | `agenthub-controller-mcp` |
| `serverInfo.version` | `0.6.0-cost-router` | `1.4.2`（产品版本 `0.6.1-preview-candidate`） |
| 入口 | `<AGENTHUB_ROOT>\scripts\bin\agenthub-mcp.cmd`，或 `python -m agenthub_workers.agenthub_mcp` | `<AGENTHUB_ROOT>\.venv\Scripts\python.exe -u <AGENTHUB_ROOT>\personal\controller\mcp_server.py` |
| 工具数 | **9** | **21**（13 只读 + 8 执行） |
| 协议 | `2025-06-18`（兼容 `2024-11-05` / `2025-03-26` / `2025-11-25`） | `2025-06-18` / `2025-11-25` |
| 职责 | 门控体检、0-Token 本地检查、受控派单、git diff 审查、异步工作流 | 工程发现、建任务、步骤调度、产物与证据、会话索引 |
| 数据根 | 读 Host Trust / 租约 / 缓存 / 工作流状态 | 启动即解析数据根，缺失直接拒绝 |

**怎么选**：

- 要「让 Worker 干活、跑测试、做审查、查授权」→ Worker MCP。
- 要「读工程、建任务、派步骤、取产物」→ Controller MCP。

两个服务可以同时装进一个客户端，但**不要把它们当成同一个服务的不同版本**：`agenthub-mcp` 没有 `agenthub_list_projects` 之类的工程管理工具，`agenthub-controller-mcp` 也没有 `ah_*` 系列。

---

## 2. 运行环境：Python 3.12 虚拟环境与工作目录

### 2.1 解释器只用安装树自带的 `.venv`

- 唯一验证过的系列是 **CPython 3.12.x**；`VERSION.json` 写的是 `python_requires: ">=3.12,<3.13"`、`python_tested: "3.12.10"`，3.13 不在支持区间。
- 标准安装环境：`<AGENTHUB_ROOT>\.venv\Scripts\python.exe`，`pyvenv.cfg` 里 `version = 3.12.10`、`home` 指向本机 `...\Python312`。
- 不要依赖 PATH 上的 `python`：这台机器上是 **3.13.16**，且 `py` 启动器不存在。安装树里有 `.venv` 时 `.cmd` 会直接用 3.12；一旦 `.venv` 缺失，`where py` 判定失败后会退到 PATH 的 `python`，也就是 3.13——那不是验收过的路径。**显式写死 `.venv\Scripts\python.exe`** 才可复现。

### 2.2 工作目录与 `PYTHONPATH`

| 启动方式 | 工作目录 | 需要的环境变量 |
| --- | --- | --- |
| `agenthub-mcp.cmd`（推荐） | 任意 | 脚本用 `%~dp0` 自设 `PYTHONPATH`，只需 `AGENTHUB_DATA_DIR` |
| `python -m agenthub_workers.agenthub_mcp` | **`<AGENTHUB_ROOT>`** | `PYTHONPATH=<ROOT>;<ROOT>\src;<ROOT>\client_integration\src;<ROOT>\antigravity\src` |
| Controller `mcp_server.py` | `<AGENTHUB_ROOT>`（规范配置里写 `cwd`） | `PYTHONPATH=<ROOT>`、`PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`、`AGENTHUB_HOME=<ROOT>` |

用 `python -m` 但不在 `<AGENTHUB_ROOT>` 下启动、又没设 `PYTHONPATH`，就会得到 `No module named agenthub_workers`——这是最常见的「服务起不来」原因。

### 2.3 一分钟自检

对 Worker MCP 发 `initialize` + `tools/list`，正确时应看到：

```text
serverInfo: {"name": "agenthub-mcp", "version": "0.6.0-cost-router"}
tools: 9 个 ah_* 工具
```

Controller MCP 用自带脚本探测（会写 `<DATA_ROOT>\mcp_ping.json`，不改任何客户端配置）：

```powershell
.\mcp_ping.cmd
```

---

## 3. 数据根声明（唯一权威，不做猜测）

所有可写表面（MCP、CLI、Panel、Controller、配额）都从 `agenthub_data_root.py` 解析数据根，只有两个声明位置：

1. `AGENTHUB_DATA_DIR`（必须是**绝对路径**），或
2. `<app_root>\config\data_root.json`（`schema` 为 `agenthub.data-root/1`，由 `wizard.cmd` 写入）。

两者同时存在时必须指向同一个目录，否则拒绝启动。**没有隐式回落**：不会退到历史目录，不会默认 `<app_root>\data`，也不会新建第二个根。

### 3.1 拒绝码

| 码 | 触发条件 |
| --- | --- |
| `DATA_ROOT_UNSET` | 两个声明都不存在；提示运行 `wizard.cmd --data-root <绝对路径>` |
| `DATA_ROOT_CONFIG_INVALID` | `config/data_root.json` 解析失败或 schema 不对 |
| `DATA_ROOT_VERSION_CONFLICT` | 数据根身份（`data_root.meta.json`）与程序 `VERSION.json` 的核心版本不一致 |
| `DATA_ROOT_TOO_BROAD` | 数据根是盘符根目录 |
| 绝对路径校验 | 传相对路径直接拒绝 |

### 3.2 最容易踩的坑：拿开发源码去连 R15 数据根

R15 的数据根属于 `0.6.1-preview-candidate`，而 `dev` 源码树（`r16-a10`）的 `VERSION.json` 是 `0.6.0-preview-candidate`。用源码树启动 Controller MCP 会直接被拒：

```text
DATA_ROOT_VERSION_CONFLICT: 数据根 ... 属于版本 0.6.1-preview-candidate，当前程序是 0.6.0-preview-candidate
```

结论：**程序树与数据根必须同版本**。读文档、做本机验证时用 R15 安装树；改代码时才用源码树，并给它配自己的数据根。

`AGENTHUB_DATA_ROOT_ALLOW_DRIFT=1` 只在 `dev`/`preview` 通道下放开版本漂移，生产与验收不要开。

---

## 4. 信任根与授权（0 次模型调用）

在 `<AGENTHUB_ROOT>` 下用交互式本地终端执行一次：

```powershell
# 1. 初始化 Host Trust、SHA-256 二进制钉扎与 runtime probe
.\provider-setup.cmd quickstart --provider antigravity-cli --yes

# 2A. 推荐：常驻信任根目录（其下子项目继承 Tier 0/1 免重复 TTY 授权）
.\provider-setup.cmd trust-root add "<TRUST_ROOT>" --provider antigravity-cli --daily-limit 50 --json

# 2B. 或为单个工程签发 8 小时 Ed25519 签名租约（向后兼容）
.\provider-setup.cmd authorize --project "<PROJECT_DIR>" --provider antigravity-cli --model claude-sonnet-5-5-medium --grant-launches 10 --hours 8 --json
```

`trust-root add` 与 `trust-root remove` **要求真实 TTY**；没有终端就 fail-closed，不会静默放行。

### 4.1 三级风险与成本分层授权

- **Tier 0（免授权自动放行）**：只读/状态/报告工具，以及 `trust-root` 内使用 `auto_allow_models` 且只输出审查报告的跨模型审查（每日软上限默认 `50`）。
- **Tier 1（信任根内常规编码）**：`trust-root` 内、不涉及外部网络/远端推送的常规执行，免弹窗并写审计日志。
- **Tier 2（强制交互式 TTY 审批）**：越出 `trust-root`（含路径穿越/符号链接逃逸）、重型或未放行模型、超每日预算、涉及敏感文件/凭据/远端推送/危险命令，严格 fail-closed。

### 4.2 状态落在哪里

| 内容 | 路径 |
| --- | --- |
| Host Trust 清单 | `<DATA_ROOT>\config\host_trust.json` |
| DPAPI 密封的主机密钥 | `<DATA_ROOT>\keys\host_trust\` |
| 签名信任根 | `<DATA_ROOT>\config\trust_roots.json` |
| 每日自动放行预算 | `<DATA_ROOT>\state\daily_auto_budget.json` |
| Tier 放行审计 | `<DATA_ROOT>\audit\tier_auth_audit.jsonl` |

### 4.3 未授权时长什么样

`ah_authorize_check` 不会签发租约，只报缺口。实测未授权工程：

```json
{"ok": true, "authorized": false, "auth_tier": "TIER_2", "reason_code": "QUICKSTART_REQUIRED",
 "blockers": ["QUICKSTART_REQUIRED", "PROJECT_POLICY_NOT_AUTHORIZED",
              "WORKER_PROFILE_NOT_AUTHORIZED", "OWNER_LEASE_REQUIRED", "LAUNCH_BUDGET_EXHAUSTED"]}
```

响应里的 `owner_action_command` 就是该跑的那条授权命令；照抄执行后重查即可。

---

## 5. 客户端 MCP 接入（项目级，不碰全局）

| 客户端 | 配置文件 | 形状 | 关键点 |
| --- | --- | --- | --- |
| Claude Code | `<PROJECT>\.mcp.json` | `mcpServers` 对象 | 项目级；`~/.claude.json` 不写 |
| Gemini CLI | `<PROJECT>\.gemini\settings.json`（全局 `~/.gemini/settings.json`） | `mcpServers` 对象 | 支持 `includeTools` 原生白名单 |
| Antigravity | `<WORKSPACE>\.agents\mcp_config.json`（全局 `~/.gemini/config/mcp_config.json`） | `mcpServers` 对象 | 支持 `disabledTools` |
| Codex | `~/.codex/config.toml`，或受信项目的 `.codex/config.toml` | `[mcp_servers.<name>]` TOML | 生成器默认关闭，只输出片段，需手工合并 |
| OpenCode | `<PROJECT>\opencode.json` | V2 的 `mcp.servers` | 用 `disabled` 不用 `enabled`；`protocol: "legacy"`、`codemode: false` |
| WorkBuddy | 应用内 MCP 编辑器 | 标准 `mcpServers` | 只能给模板，绕过 UI 写文件会被覆盖或忽略 |

生成器不会写全局配置：目标落在 `~/.codex`、`~/.claude` 或用户主目录时会直接 `REFUSED_GLOBAL_CONFIG_PATH`。

### 5.1 Worker MCP 的条目

```json
{
  "mcpServers": {
    "agenthub": {
      "command": "<AGENTHUB_ROOT>\\scripts\\bin\\agenthub-mcp.cmd",
      "args": [],
      "env": { "AGENTHUB_DATA_DIR": "<DATA_ROOT>" }
    }
  }
}
```

跨平台或自定义环境用 Python 直启（注意 `cwd` 必须是安装根）：

```json
{
  "mcpServers": {
    "agenthub": {
      "command": "<AGENTHUB_ROOT>\\.venv\\Scripts\\python.exe",
      "args": ["-B", "-X", "utf8", "-m", "agenthub_workers.agenthub_mcp"],
      "cwd": "<AGENTHUB_ROOT>",
      "env": {
        "PYTHONPATH": "<AGENTHUB_ROOT>;<AGENTHUB_ROOT>\\src;<AGENTHUB_ROOT>\\client_integration\\src;<AGENTHUB_ROOT>\\antigravity\\src",
        "AGENTHUB_DATA_DIR": "<DATA_ROOT>"
      }
    }
  }
}
```

### 5.2 Codex 的 TOML 片段

Codex 读 `[mcp_servers.*]`，Worker MCP 的片段长这样（路径用正斜杠更稳）：

```toml
[mcp_servers.agenthub]
command = "<AGENTHUB_ROOT>/scripts/bin/agenthub-mcp.cmd"
args = []
env = { AGENTHUB_DATA_DIR = "<DATA_ROOT>" }
```

要点：`mcp_servers`（下划线，不是 `mcpServers`）；命令必须是绝对路径；生成的只是片段，合并进 `~/.codex/config.toml` 是你自己的操作，本产品不会代写。Codex 的格式证据只到「搜索片段」级别，本包没有起过 Codex 进程做端到端验证——接完请自己发一次 `initialize` 核对 `serverInfo`。

### 5.3 Controller MCP 的条目

```json
{
  "mcpServers": {
    "agenthub-controller": {
      "type": "stdio",
      "command": "<AGENTHUB_ROOT>\\.venv\\Scripts\\python.exe",
      "args": ["-u", "<AGENTHUB_ROOT>\\personal\\controller\\mcp_server.py"],
      "cwd": "<AGENTHUB_ROOT>",
      "env": {
        "PYTHONPATH": "<AGENTHUB_ROOT>",
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "AGENTHUB_DATA_DIR": "<DATA_ROOT>"
      }
    }
  }
}
```

---

## 6. Worker MCP：9 个工具

入口：`agenthub-mcp.cmd` / `python -m agenthub_workers.agenthub_mcp`。`tools/list` 恒返回 9 个，服务端没有 read-only profile 开关——只读性由每个工具自身的行为保证，要裁剪只能用客户端侧的 `includeTools` / `disabledTools`。

| 工具 | 定位 | 模型调用 | 门控与边界 |
| --- | --- | --- | --- |
| `ah_status` | 只读体检：Host Trust、provider 指纹钉扎、有效租约、可选工程就绪 | 0 | 纯只读 |
| `ah_authorize_check` | 严格只读的门控核验：Host Trust、项目策略、worker profile、Ed25519 租约、launch budget；缺失时给 `owner_action_command` | 0 | 只读，**不签发租约、不写任何状态** |
| `ah_review_git_diff` | 自动推导 git diff + 本地头文件/接口依赖，核验授权后跑一次跨模型独立审查并把报告写进工程 | `dry_run`/拦截/缓存命中 = 0；实际审查 = 1 | 复用 `inspect_project_authorization` + HostLaunchBroker；无租约即 `BLOCKED` |
| `ah_read_review_report` | 只读读取工程内审查报告（默认 `outputs/review_report.md`），带穿越/符号链接防护、`severity_filter` 与 `max_chars` 截断 | 0 | 仅限工程内非敏感常规文本 |
| `ah_run_local_check` | 在工程内跑有界白名单测试/构建命令，返回退出码 + 精简失败摘要 | 0 | 白名单可执行文件、无 shell 元字符、禁 `python -c`、git 仅只读子命令、路径不得逃出工程 |
| `ah_dispatch_task` | 派发有界编码/补测/定点修复任务，复用信任根 Tier 1 免提示授权与 `--from-git-diff` 上下文 | `dry_run` = 0；正常派单 = 1 | 必须给 `expected_artifacts`；默认 `from_git_diff: true` |
| `ah_parallel_dispatch` | 2–4 个互斥任务在干净 HEAD 上并发，合并后跑统一回归，成功才建本地候选分支 | 每任务 1（`dry_run` = 0） | `dry_run` 默认 `true`；`regression_command` 必须是 `python -m unittest` / `python -m pytest ...`；HEAD 被改动即拒绝 |
| `ah_workflow_run` | 异步多阶段工作流：implement → verify（可选）→ independent_review → 可选自动修复，立即返回 `run_id` | ≥2（实现 + 审查）；`review_only` = 1 | 授权失败 `BLOCKED`；`precheck` 已绿且属纯修复角色时 `SHORT_CIRCUITED`，0 次模型请求 |
| `ah_task_status` | 只读轮询 `ah_workflow_run` 的 `run_id`，返回阶段进度与最终报告路径；省略 `run_id` 则列最近运行 | 0 | 纯只读 |

### 6.1 按用途分组

- **门控体检**：`ah_status`、`ah_authorize_check`。
- **0-Token 本地**：`ah_run_local_check`、`ah_task_status`。
- **报告读取**：`ah_read_review_report`。
- **会消耗模型调用**：`ah_review_git_diff`、`ah_dispatch_task`、`ah_parallel_dispatch`、`ah_workflow_run`。

### 6.2 推荐调用顺序

1. `ah_status` 看 Host Trust 是否就绪。
2. `ah_authorize_check` 看目标工程是否已授权，缺什么补什么。
3. `ah_run_local_check` 先跑本地检查（0-Token）。
4. `ah_review_git_diff`（先 `dry_run: true` 看会送什么上下文）或 `ah_dispatch_task`。
5. 需要多阶段时 `ah_workflow_run` + `ah_task_status` 轮询。

### 6.3 git diff 上下文自动推导

`ah_review_git_diff`、`ah_dispatch_task`、`ah_workflow_run` 共用同一套规则（CLI 的 `--from-git-diff` 同源）：

- 未指定 `base_ref`：先收工作区变更（`git diff HEAD` + 未跟踪非忽略文件），工作区干净才回退 `HEAD~1..HEAD`。
- `include_deps`（默认开）：最多 2 跳，接口/头文件优先，支持 C/C++ `#include`、Python `import`、JS/TS 相对 `import`、Rust `mod`；严格限定在工程内，过滤 `.env`/凭据/二进制/符号链接/超大文件。
- 上限：`max_files`（默认 24，1..100）、`max_total_bytes`（默认 524288 即 512 KiB，1024..8388608）；`dep_summary_mode` 默认 `summary` 只送签名，省配额。
- diff 与显式输入都为空 → 直接 `BLOCKED / GIT_DIFF_EMPTY`，0 次模型调用。

---

## 7. Controller MCP：独立服务，21 个工具

- 名字是 `agenthub-controller-mcp`，版本 `1.4.2`；兼容区间按 `[1.4.2, 2.0.0)` 判定，低于或高于都会判为不兼容。
- 运行时 `tools/list` 为 **21** 个：13 个只读 + 8 个执行。早期文档写的 18 已过期，以运行时返回为准。
- 只读（13）：`agenthub_list_projects`、`agenthub_read_project`、`agenthub_get_status`、`agenthub_get_status_batch`、`agenthub_get_artifacts`、`agenthub_summarize`、`agenthub_sessions`、`agenthub_memory_handoff`、`agenthub_read_memory`、`agenthub_get_execution_evidence`、`agenthub_client_capabilities`、`agenthub_project_locate`、`agenthub_project_identity`。
- 执行（8）：`agenthub_create_task`、`agenthub_dispatch_batch`、`agenthub_cancel`、`agenthub_resume`、`agenthub_reconcile`、`agenthub_project_init`、`agenthub_project_register`、`agenthub_project_migrate`。
- 生成器默认按 `AGENTHUB_MCP_PROFILE=readonly` 出配置：服务端在 `tools/list` 与 `tools/call` 两侧同时裁剪，执行类工具直接回 `READ_ONLY_PROFILE`；把该变量改成 `all` 才会暴露全部 21 个。

工程路径要传**绝对路径**；`agenthub_list_projects` 返回的 `path` 是数据根相对路径（`projects/<name>`），要自己拼 `<DATA_ROOT>/<path>` 再用。

---

## 8. 0-Token 本地执行的准确含义

**含义**：一次工具调用不产生任何模型请求——返回里 `model_requests: 0`，不启动 provider 进程，不占用租约/launch budget，不写 token 账。它只是在本机起一个有界子进程。

**属于 0-Token 的情形**：

- `ah_status`、`ah_authorize_check`、`ah_read_review_report`、`ah_run_local_check`、`ah_task_status` 全程。
- `ah_review_git_diff` 的 `dry_run: true`、缓存命中（同一指纹且报告 SHA-256 一致）、以及一切被门控拦下的情况。
- `ah_dispatch_task` / `ah_workflow_run` 的 `dry_run: true`，以及 `precheck_command` 已通过、任务属于纯修复角色时的 `PRECHECK_ALREADY_GREEN` 短路。

**不等于零成本**：它仍消耗本机 CPU、磁盘与时间；工具描述和返回内容也会进入调用方 AI 的上下文，产生调用方自己的 token。所以「0-Token」限定的是 **AgentHub 侧不发模型请求**，不是「整条链路免费」。

**实测返回形状**：

```json
{"schema": "agenthub.mcp.local-check/1", "ok": true, "status": "PASSED", "exit_code": 0,
 "command": ["git", "status", "--short"], "failed_cases": [], "truncated": false,
 "duration_ms": 172, "model_requests": 0}
```

**被拦时**同样是 0 次模型调用：

```json
{"schema": "agenthub.mcp.local-check/1", "ok": false, "status": "BLOCKED",
 "reason_code": "DANGEROUS_COMMAND_BLOCKED", "reason_detail": "Dangerous command pattern blocked.",
 "model_requests": 0}
```

**边界**（`ah_run_local_check`）：

- 可执行文件必须是白名单内的**裸命令名**，带目录分隔符直接拒；硬拒名单包含删除/格式化/网络/注册表/提权/`cmd`/`powershell` 等。
- 参数不得含 shell 元字符（`;&|` 反引号 `><` 换行 `$(`），不得穿越工程根，不得指向敏感文件或工程外绝对路径。
- `python` 只允许 `-m <白名单模块>` 或工程内 `.py` 脚本；`git` 只允许 `status`/`diff`/`log`/`show`/`rev-parse`；`npm`/`pnpm`/`yarn` 禁 `publish`/`login`/`exec`/`dlx`。
- 额外放行只能靠工程内 `.agenthub_personal/local_check_policy.json` 的 `allowed_commands` 或本次调用的 `allowed_commands`。
- `timeout` 默认 120 秒（上限 600），`max_chars` 默认 4000（上限 32000），超出截断并标记 `truncated`。

---

## 9. 旧版本 / 错误绑定的识别（只读，不改配置）

老安装里常见的三类坏绑定：指向已退役 `agenthub-leader` 网关、指向另一份安装树、指向 `1.4.2` 之前的服务端。用只读检测器识别：

```powershell
& "<AGENTHUB_ROOT>\.venv\Scripts\python.exe" tools\leader_connect\detect_mcp_binding.py `
  --project "<PROJECT_DIR>" `
  --root "<AGENTHUB_ROOT>" `
  --json
```

- 扫描范围：`<PROJECT>\.codex\config.toml`、`<PROJECT>\.mcp.json`、`<PROJECT>\.agents\mcp_config.json`，加上 `~/.codex/config.toml` 与 `~/.gemini/settings.json`；需要更广时用 `--extra-config` 显式追加。
- 只统计名字或条目里含 `agenthub` 的服务器，逐条给分类。

| 分类 | 含义 |
| --- | --- |
| `OK` | 指向本安装树的 Controller `mcp_server.py`，服务名与版本都在兼容区间 |
| `LEGACY_GATEWAY` | 路径或服务名指向退役的 leader 网关（`ah_mcp_live_poc` / `gateway-mock`） |
| `WRONG_ROOT` | 脚本存在，但不是 `<ROOT>\personal\controller\mcp_server.py` |
| `OLD_SERVER_NAME` | 服务名不是 `agenthub-controller-mcp` |
| `OLD_VERSION` | 服务端版本低于 `1.4.2` |
| `INCOMPATIBLE_VERSION` | 服务端版本 ≥ `2.0.0` |
| `PYTHON_TOO_OLD` | 命令里的解释器低于 3.10 |
| `CONFIG_INCOMPLETE` | 配置里写的脚本不存在 |

检测器对每个文件做「前 / 后 SHA-256 对比」，`status` 为 `DETECT_OK` 表示一个字节都没改；`DETECT_VIOLATION` 说明有文件在扫描期间被外部改动。**它只报告不修复**：改哪个文件、怎么改由你决定，本产品不代写全局配置，也不删除旧条目。

---

## 10. 本指南的边界

- **不调用付费模型**：文档与本机验证只用 0-Token 工具（`initialize` / `tools/list` / `ah_status` / `ah_authorize_check` / `ah_run_local_check` / `ah_task_status`）。真要跑审查或派单，必须先完成第 4 节的授权。
- **不改用户配置**：不写 `~/.codex/config.toml`、`~/.gemini/settings.json`、`~/.claude.json`；只生成项目级文件或片段。
- **不改业务代码**：接入只需要配置与命令，不需要动目标工程源码。
- **不跨版本拼装**：源码树与数据根版本必须一致，别拿开发树去连验收数据根。
- **不在本版本**：在线 Worker 全开、自动发现所有已有工程、通过 MCP 修改授权/预算（这些必须走 `provider-setup.cmd` 或 `agenthub-admin.cmd`）。