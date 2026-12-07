# AgentHub 完整使用教程（v0.4.2-preview）

> 读者假设：从未用过 AgentHub，机器上有官方 Python 3.12，会开 PowerShell。
> 全程离线可完成；只有“在线客户端”一节需要额外授权，本教程不会引导你付费。
> 5 分钟版见根目录 `QUICKSTART.md`；本文是它的展开版，遇到报错查 `TROUBLESHOOTING.md`。

## 0. 先建立三个概念

| 概念 | 是什么 | 不是什么 |
|---|---|---|
| **程序根**（`AGENTHUB_ROOT`） | 安装目录，代码、venv、`config.json` 在这里 | 不放你的工程数据 |
| **数据根**（`AGENTHUB_DATA_DIR`） | 独立目录，`projects/`、`s03/`、`memory/`、`l05_ctl/` 在这里 | 不能等于程序根 |
| **project** | 数据根下的一个状态目录，含 `.agenthub_personal/state.json` | 不是“代码仓库”的同义词，也不是 workspace |

`workspace` 是 `project_init` 的参数，用来指定状态目录；它和你的源码目录可以是同一个路径，也可以分开。**不要**把两者混着用——这是首次用户最常见的误解。

## 1. 安装

```powershell
# 1) 选两个绝对路径，后面所有命令都用它们
$env:AGENTHUB_ROOT     = "<AGENTHUB_ROOT>"
$env:AGENTHUB_DATA_DIR = "<DATA_ROOT>"
$env:AGENTHUB_PANEL_PORT = "8765"

# 2) 解压发行包到 $env:AGENTHUB_ROOT（资源管理器或 Expand-Archive 均可）
# 3) 安装
cd $env:AGENTHUB_ROOT
.\install.cmd
```

预期：结尾出现 `[DONE] AgentHub installed at …` 与 `[NEXT] start.cmd`。实测冷安装 36.8 s（主要花在建 venv 和装 3 个离线 wheel）。

检查：

```powershell
.\agenthub.cmd where
```

会打印程序根、数据根、日志、配置位置。**数据根必须显示你设置的路径**；如果显示 `<legacy-data-root>`，说明环境变量没生效，先解决再继续（见 T-05）。

## 2. 首次启动（向导）

```powershell
.\wizard.cmd --client local --mode offline
```

为什么带参数：向导只有交互式实现，在脚本/非 TTY 下会卡在 `Client [local]:`。带参数后 0.9 s 完成，写出 `config.json`。

然后：

```powershell
.\agenthub.cmd start
```

12 s 内控制台在 `http://127.0.0.1:8765/start.html` 可访问。主控制台的导航是：首页、AI 管理、任务中心、工作空间、成本中心、文件权限、历史与记忆、设置；项目接入另在 `/projects.html`（S03）。

自检：

```powershell
.\agenthub.cmd doctor
.\agenthub.cmd status
```

基线包在 wizard 之后会报 `digest 与构建记录不一致`，这是 `config.json` 被计入摘要导致的假警报（F-09/T-02）。未打补丁时可忽略，但要知道它不是“包坏了”。

## 3. 导入已有代码工程

**推荐：复制导入，不原地 init。**

```powershell
.\agenthub.cmd import D:\work\pricekit --mode copy --name pricekit
```

- `--mode copy`：复制到 `<数据根>\projects\imp_<源目录名>`（`--name` 只改显示名），源目录不动（推荐）。
- `--mode link`：登记原路径，不复制；适合你确定会长期维护的仓库。
- `--mode register`：只登记一个**已有 AgentHub 状态**的目录，不复制、不初始化。

命令行导入后，项目会出现在控制台首页的项目下拉；S03“项目接入”页仍是空的。若要让 S03 目录也有记录，在页面走一次导入（`import-plan` → `import-apply`），实测会生成 `prj_…` 并自动给 `read_only` 授权。

**为什么不直接 `project_init` 仓库**：实测会向仓库写 `.agenthub_personal/`（state、worker policy、memory、quota、events）、`.agents/mcp_config.json`、`.mcp.json`、`inputs/goal.md`、`inputs/contract.md`、`results/`、`runs/`。之后控制台导入会因 `inputs/goal.md`/`inputs/contract.md` 报 `E_IMPORT_CONFLICT`（F-03）。已经污染的话按 T-08 清理。

## 4. 配置 MCP 客户端

### 4.1 Claude Code / DeepSeek（项目级 `.mcp.json`）

```powershell
.\.venv\Scripts\python.exe -m agenthub_n03 mcp generate --client claude-code --project-dir "<DATA_ROOT>\projects\pricekit"
```

生成后打开 `.mcp.json` 核对三件事：

1. `command` 指向**这个安装**的 venv python；
2. `PYTHONPATH` 指向程序根；
3. **`AGENTHUB_DATA_DIR` 存在且等于你的数据根**。

第 3 点是硬要求：缺了它，服务端会静默读取启动器默认根，你会在客户端里看到别人的工程（实测只列出 `online_handoff_synthetic`，而本数据根有 5 个工程，F-01）。

已有 `.mcp.json` 时加 `--merge`；报 `MCP_SERVER_CONFLICT` 说明已有条目指向另一个安装，删条目或改指向。

### 4.2 Codex / OpenCode

```powershell
.\.venv\Scripts\python.exe -m agenthub_n03 mcp generate --client codex --project-dir "<DATA_ROOT>\projects\pricekit"
.\.venv\Scripts\python.exe -m agenthub_n03 mcp generate --client opencode --project-dir "<DATA_ROOT>\projects\pricekit"
```

Codex 输出 TOML 片段，需要你手工合并到 Codex 配置；向导不会改全局配置。

### 4.3 WorkBuddy / 豆包

v0.4.0 **没有**这两家的项目级 MCP 格式，命令会返回：

```json
{"status": "UNSUPPORTED", "reason": "NO_VERIFIED_PROJECT_MCP_FORMAT_FOR_THIS_CLIENT"}
```

可用做法只有一个：把 `EXAMPLES.md` 第 8 节的可移植 stdio JSON 手工填进客户端的“自定义 MCP / stdio 服务”入口（前提是客户端提供该入口）。不要对外说“已支持 WorkBuddy”。

### 4.4 Local

Local 是内置确定性执行器，不需要 MCP 配置。它只用于验证整条流水线，`implement` 写的是固定计算器，不改你的业务代码（F-05/R-02）。

## 5. 用 MCP 创建 / 定位项目

连接成功后先列：

```json
{"tool": "agenthub_list_projects", "arguments": {}}
```

返回 `projects[].path` 形如 `projects/pricekit`。**不要直接回传**；拼成绝对路径：

```text
<DATA_ROOT>/projects/pricekit
```

再读：

```json
{"tool": "agenthub_read_project",
 "arguments": {"project": "<DATA_ROOT>/projects/pricekit"}}
```

判断标准：`ok:true` 且有 `counts`。若 `NOT_INITIALIZED`，看响应里的 `project` 字段——它是服务端真实查找路径，通常能一眼看出拼错到了程序根（F-02）。

新建项目：

```json
{"tool": "agenthub_project_init",
 "arguments": {"project": "<DATA_ROOT>/projects/demo",
               "goal": "给价格模块补一个折扣顺序回归用例"}}
```

它会种下 6 步默认计划（需求 → 实现 → 测试 → 验证 → 审查 → 汇总）。想放到别处，用 `workspace` 指定状态目录，但仍建议放在数据根 `projects/` 下。

## 6. 创建任务与规划

先看模板：`agenthub.cmd workflows` 打印四个入口——快速修复、并行开发、软件测试、版本发行，实测都显示 `ready`。这个命令只是目录，不执行；真正落地仍是下面的 `create_task` 步骤。

三种方式，按能力从弱到强：

1. **goal-only**（最简单，但当前有坑）：`create_task(project, goal)` 会替换默认计划。实测在未登记 worker policy 的新工程上会报 `PROJECT_NOT_AUTHORIZED`，而紧接着 `dispatch_batch` 又能把默认 6 步跑完（F-06）。
2. **显式 specs**（最可控）：每步给 `step_id/title/role/agent/depends_on/expected_artifacts`。注意 `agent=local` 只能做 `requirements/tests/verify/review/summarize`，写 `implement` 会被拒：`CAPABILITY_MISSING: local cannot satisfy code`（F-05）。
3. **在线客户端 specs**：把 `agent` 换成已认证、有预算的客户端；默认全关，见第 11 节。

最小可跑路径：`project_init(goal)` → 直接 `dispatch_batch`，不要自己重写 specs。

## 7. 用 Local 完成首次任务

```json
{"tool": "agenthub_dispatch_batch",
 "arguments": {"project": "<DATA_ROOT>/projects/demo",
               "wait": true, "timeout": 300}}
```

预期（实测 5.9–8.3 s）：

```json
{"ok": true, "finished": true,
 "status": {"COMPLETED": 6, "total": 6},
 "summary": {"all_completed": true, "artifacts_verified": 9, "artifacts_total": 9,
             "telemetry": {"model_requests": 0, "local_launches": 6}}}
```

看产物：

```json
{"tool": "agenthub_get_artifacts",
 "arguments": {"project": "<DATA_ROOT>/projects/demo", "include_content": true}}
```

不想开 MCP 客户端时，也可以走控制台：首页选中项目 → **执行当前项目**。等价 API 实测返回 `run_id/pid`，15 秒后 6/6、9 产物（`evidence/console/ui_first_run.json`）。

注意：Local 不写你的业务代码；`src/calc.py` 是演示计算器。它的价值是证明“计划 → 执行 → 产物 → 证据”闭环通了。

## 8. 审批、结果、报告

### 8.1 文件权限

1. 控制台“项目”页的权限区（底层 `POST /api/s03/action` 的 `grant-preview`）生成 ticket。`mode` 用 `files_writable`，写白名单如 `["src/**","tests/**"]`；传 `mode="write"` 会得到 `E_BAD_MODE`。
2. 网页“批准”只会返回 `410 MANUAL_CLI_REQUIRED`——设计如此。
3. 到真实终端：

```powershell
cd $env:AGENTHUB_ROOT
.\.venv\Scripts\python.exe -m agenthub_projects approve <ticket> --approver <你的名字>
```

实测输出 `授权已更新：active` 与 `K07 revision：…`。`read_only` 授权在导入后自动生效，无需 ticket。

### 8.2 结果与证据

```json
{"tool": "agenthub_summarize", "arguments": {"project": "<DATA_ROOT>/projects/demo"}}
{"tool": "agenthub_get_execution_evidence",
 "arguments": {"project": "<DATA_ROOT>/projects/demo",
               "step_id": "STEP-04", "attempt": 1, "kind": "summary"}}
```

`attempt` **从 1 开始**，0 永远 not found。基线包对 Local 恒 not found（F-07），打补丁 0002 后返回 `RESULT_READY` + 产物哈希 + `evidence_ref`。

### 8.3 报告

```powershell
.\agenthub.cmd report --project "<DATA_ROOT>\projects\demo"
.\agenthub.cmd report --project "<DATA_ROOT>\projects\demo" --save
```

不带 `--project` 会取项目列表第一个，容易看错工程（F-14）。

“任务中心”页只聚合 N02 账本，MCP dispatch 不写该账本，所以会出现“工程 6/6 完成、任务页 0 条”（F-10）。看项目页或 `report`，不要以为任务没跑。

## 9. 看懂三类错误

| 你看到的 | 含义 | 该做什么 |
|---|---|---|
| `NOT_INITIALIZED` | 路径下没有 `state.json` | 看响应里的 `project` 实际路径；改绝对路径或先 init |
| `PROJECT_NOT_AUTHORIZED` | 工程不在 `worker_policy.json` | 重新 `project_init` 或补 policy |
| `CAPABILITY_MISSING` | 客户端能力不足（如 Local 做 code） | 换角色或换客户端 |
| `CONTROLLER_ERROR` | 工具内部异常（路径/权限/状态） | 读 `message` 里的异常类名，对照 TROUBLESHOOTING |
| `MISSING_ARGUMENT` / `UNKNOWN_TOOL` | 参数/工具名错 | 对照 `MCP_GUIDE.md` |
| `DATA_ROOT_UNSET` | 生成配置时没设数据根（补丁版） | 按 `next_command` 设置后重试 |

模型未认证、预算不足、权限拒绝目前**不会**以专门错误码出现：默认预算 0、Worker 全关、`codex` 在禁止列表；在工程未 init 时先被 `Project not initialized` 挡住（本次实测未触达预算校验，故不引用具体预算文案）。要开通必须产品侧改 policy + 完成认证/订阅/预算，并在本机终端审批。

### 9.1 三类“被拒绝”的辨认方法

| 类型 | 先看哪里 | 本版本典型表现 |
|---|---|---|
| 模型未认证 | `agenthub_client_capabilities` 的 `clients[]`、`agenthub clients` | `CAPABILITY_DECLARED` / `INSTALLED_ONLY` / `verified: 0`；没有认证就不会进入派发 |
| 预算不足 | `agenthub_read_project` 的 `budget{limit,remaining}` | 默认 `limit:0, remaining:0`；没有余额时在线步骤无法执行 |
| 权限拒绝 | 操作返回的 `code` / HTTP 状态 | `CAPABILITY_MISSING`、`PROJECT_NOT_AUTHORIZED`、401 `SESSION_REQUIRED`、403 `STATE_TOKEN_REQUIRED`、410 `MANUAL_CLI_REQUIRED` |

辨认顺序：先确认工程已 init 且路径是绝对路径，再看客户端状态，最后看预算与授权；不要一上来就改代码。

## 10. 独立浏览器工作空间

```powershell
cd $env:AGENTHUB_ROOT\modules\s05_browser_workspace
& "$env:AGENTHUB_ROOT\.venv\Scripts\python.exe" -m agenthub_browser_workspace demo --headless
```

基线包会报 `BROWSER_LAUNCH 未找到可复用的 K06 浏览器适配器`，尽管 `tools\browser` 就在程序根（F-08）。临时设：

```powershell
$env:AGENTHUB_BROWSER_WS_K06_ROOT = "$env:AGENTHUB_ROOT\tools\browser"
```

打补丁 0005 后不需要该变量，27/27 步、5.9 s。演示是**合成访客**（SIMULATED_GUEST），不启动真实桌面 VM；截图写到 `modules\s05_browser_workspace\evidence\demo-shots\`。

## 11. 在线客户端（仅说明边界，不引导付费）

- `agenthub clients` 会显示“已安装 7、已验证 0”：Claude Code/DeepSeek/Codex/OpenCode 只是 `CAPABILITY_DECLARED`，豆包/WorkBuddy `INSTALLED_ONLY`，Local `LOCAL_AVAILABLE`。
- 默认预算 0（`read_project` 的 `budget.limit=0`）、Worker 全关、`codex` 在全局禁止列表。
- 即使 `client_capabilities.available=true`，也只代表文件在位，不代表已认证或有额度。
- 开通需要：policy 显式允许 → 客户端认证/订阅 → 预算预留 → 本机终端审批。四步缺一不可，控制台没有一键开关。

## 12. 升级、停止、恢复配置

### 停止

```powershell
.\agenthub.cmd stop
```

### 升级（换程序目录，保留数据）

1. 备份 `config.json`、`first_run.receipt.json`（都在程序根）。
2. 解压新版本到 `<AGENTHUB_ROOT>_next`（实测 9.2 s），在新目录 `install.cmd`。
3. 把备份的两个文件复制到新目录；`AGENTHUB_DATA_DIR` 保持不变。
4. 用新目录 `start`。实测 5 个工程、S03 目录、历史全部保留。

`agenthub.cmd update-check` 只打印保护清单（projects/console-state/memory/permissions/runtime-data/config/personal-registry），**不会**自动升级；v0.4.0 没有内置 updater。

### 恢复配置

- 配置丢了 → 重跑 `wizard.cmd --client local --mode offline`。
- 只想改端口 → `$env:AGENTHUB_PANEL_PORT` 后重启。
- MCP 配置丢了 → 重新 `mcp generate`；务必核对 `AGENTHUB_DATA_DIR`。

## 13. 哪些功能仅离线验证

| 功能 | 本版本状态 |
|---|---|
| Local 6 步流水线 | 真实执行，离线可复现 |
| MCP 18 工具 | 真实 stdio 调用已验证 |
| 控制台页面/API | 真实 HTTP，页面 200 |
| 授权 | 网页申请 + 本机 CLI 批准，已验证 |
| 浏览器工作空间 | 合成访客 + 真实 Chromium，已验证 |
| 在线模型/Worker | **未启动**；默认关闭，无认证/预算 |
| WorkBuddy 项目级 MCP | **未验证格式**，只给可移植 JSON |
| VMware 桌面 | 未就绪（doctor 唯一 WARN） |

## 14. 一页检查清单

- [ ] `agenthub.cmd where` 的数据根是我设置的
- [ ] `doctor` 没有 RED；WARN 只有 VMware
- [ ] 项目是绝对路径，`read_project` 返回 `ok:true`
- [ ] MCP 配置里有 `AGENTHUB_DATA_DIR`
- [ ] 客户端 `list_projects` 看到的是我的工程
- [ ] Local 跑完 `model_requests=0`
- [ ] 证据 `attempt=1` 能取到（补丁版）
- [ ] 审批在本机 CLI 完成，不是网页
- [ ] 没有把 WorkBuddy 写成“已支持”
