# AgentHub 故障排查（v0.4.0-preview，按真实报错索引）

每条都给出：**你会看到什么 → 为什么 → 怎么修**。错误码与文本来自本机实测。

## 安装 / 首次启动

### T-01 `wizard.cmd` 卡在 `Client [local]:` 不动
**原因**：向导只实现了交互式输入；在非 TTY（脚本、CI、远程 shell）里读不到回车。
**修复**：改用非交互参数：

```powershell
.\wizard.cmd --client local --mode offline
```

实测 0.9 s 生成 `config.json`。在资源管理器里双击 `wizard.cmd` 则正常交互。

### T-02 `agenthub.cmd doctor` 报 `[WARN] digest 与构建记录不一致（发行渠道代表文件被改动）`
**原因**：`config.json`、`first_run.receipt.json` 被算进源码摘要。按官方步骤（install → wizard）操作后必然出现，容易误判为“包被篡改”。
**修复**：应用 `patches/0003-source-digest-excludes.patch`；改过任何源码后重建摘要（见 `patches/README.md` 的命令）。重建后实测 `OK 16 · WARN 1`，唯一 WARN 是 VMware 未就绪。

### T-03 启动后 `agenthub.cmd status` 的“日志”路径不存在
**现象**：状态里写 `…\scripts\state\l05.log`，但该文件没有；真实日志在 `<数据根>\l05_ctl\l05.log`。
**处理**：以数据根下的日志为准；这是展示路径不一致，不影响运行。排查控制台启动失败时看 `l05_ctl\l05.log`。

### T-04 端口冲突
控制台默认 `8765`；S05 合成站点固定 `8899`，S05 面板 `8799`。把控制台设成 8899 会和浏览器工作空间演示互抢。
**修复**：`$env:AGENTHUB_PANEL_PORT="8765"`；跑 S05 前先 `agenthub.cmd stop` 或换端口。

## 数据根 / 工程身份

### T-05 MCP 客户端列出的是别人的工程（如 `online_handoff_synthetic`）
**原因**：生成的 `.mcp.json` / `.agents/mcp_config.json` 只有 `PYTHONPATH`、`PYTHONUTF8`、`AGENTHUB_HOME`，**没有 `AGENTHUB_DATA_DIR`**。服务端于是回落到启动器默认 `<legacy-data-root>`，实测列出 1 个无关工程。
**修复**：手工加 `"AGENTHUB_DATA_DIR": "<你的数据根>"`，或应用 `patches/0004` 后重新生成；旧配置可直接编辑补上这一行。验证：`agenthub_list_projects` 应返回你自己的工程列表。

### T-06 用 `list_projects` 返回的 `path` 调 `read_project` 报 `NOT_INITIALIZED`
**原因**：列表里的 `path` 是 `projects/<name>`（数据根相对），而 `read_project` 把相对路径拼到**程序根**。实测会拼成 `…\_install\AgentHub_v0.4.0-preview\projects\v08-demo`。
**修复**：拼绝对路径：

```text
<DATA_ROOT>/projects/v08-demo
```

响应里的 `project` 字段就是服务端实际查找路径，先看它再改。这是 Issue #1，U07 负责修根因；V08 只补 `next_action` 提示。

### T-07 短名 `demo` 找不到工程
同 T-06：短名按程序根解析。传绝对路径，或等 U07 的统一解析上线。

### T-08 对已有仓库 `project_init` 后，控制台导入报 `E_IMPORT_CONFLICT`
**现象**：`源目录存在与 AgentHub 元数据冲突的文件: inputs/goal.md, inputs/contract.md`。
**原因**：init 把 `inputs/goal.md`、`inputs/contract.md` 写进了仓库；S03 导入把它们视为元数据冲突。
**修复**：导入**原始**仓库的干净副本（或先 `agenthub.cmd import --mode copy` 再在副本里 init）。已被污染的仓库：先核对内容，确认是 init 生成的 `inputs/goal.md`、`inputs/contract.md` 后再删除，并移除 `.agenthub_personal/`、`.agents/mcp_config.json`、`.mcp.json`；`results/`、`runs/` 若为空也可一并清理。**不要**删除仓库原有的业务文件。

### T-09 工程建好了，S03 项目接入页（`projects.html`）却是 0 个
**原因**：控制台“项目”页读 S03 目录（`<数据根>\s03\catalog.json`），MCP/CLI 建的项目只落在 `<数据根>\projects\`，两者不共享发现规则。实测同机 5 个项目、S03 `count: 0`。
**修复**：在控制台走一次“导入”（`import-plan` → `import-apply`），或先用 S03 导入再用 MCP。不要以为 MCP 建的项目会自动出现在项目页。

## MCP 调用

### T-10 `agenthub_create_task` 报 `PROJECT_NOT_AUTHORIZED`
**原文**：`PermissionError: PROJECT_NOT_AUTHORIZED: project is not declared in any worker policy`。
**原因**：工程未登记到 `<工程>/.agenthub_personal/worker_policy.json`；用 `project_init` 生成的工程通常有，手工拷贝/外部工程没有。
**修复**：重新 `project_init` 该工程（幂等），或按现有 `worker_policy.json` 结构补一条；改完复跑。实测新建工程 goal-only 建计划仍会被拒，而 `project_init` 自带的 6 步计划可直接 dispatch——两套入口的授权口径不一致，属已知问题。

### T-11 `CAPABILITY_MISSING: local cannot satisfy code`
**原因**：`local` 的能力是 `text/file_write/run/review/deterministic`，没有 `code`；`role=implement` 需要 `code`。
**修复**：不要用 `specs` 声明 Local 做实现；用 `project_init(goal)` 的默认 6 步计划，或把该步 `agent` 换成已授权的在线客户端（默认全关，见 T-13）。

### T-12 `agenthub_get_execution_evidence` 报 `execution evidence not found`
**原因（已修）**：证据根硬编码在程序根 `personal/workers/evidence`，且 Local 在隔离 `workers/runs/runs/<run>/work` 里执行，旧匹配条件把所有记录过滤掉。
**修复**：应用 `patches/0002`。修复后 `attempt=1` 返回 `RESULT_READY` + 产物哈希；注意 **attempt 从 1 开始**，`attempt=0` 永远 not found。

### T-13 想用在线模型却没有任何反应
**原因**：默认预算为 0（`read_project` 返回 `budget.limit: 0`）、Worker 全关、`codex` 在全局禁止列表；`client_capabilities` 的 `available: true` 只说明“客户端文件在位”，不代表已认证/有预算。
**注意**：本次实测在工程未 init 时就被 `Project not initialized` 挡住，没有触达预算/认证校验，因此不对具体预算报错文案作断言。
**修复**：本版本不提供一键开通。需要产品负责人显式开启 policy、完成认证/订阅/预算，并在真实终端审批。普通上手请只用 Local，`summary.telemetry.model_requests` 应为 0。

### T-14 `agenthub_resume` 对已完成工程也返回 `run_id`
**原因**：resume 会无条件起一次调度；没有 ready 步骤时立即结束，`running=false`，但多一条 run/证据目录。
**处理**：无副作用可忽略；脚本里先 `get_status` 判断 `all_completed` 再决定是否 resume。

## 控制台 / 权限 / API

### T-15 直接 `GET /api/v04/identity` 返回 401
**原因**：该接口需要 `l05_session` cookie（`GET /` 下发）。START_HERE 里的“无 cookie 冒烟”写法已过时。
**修复**：先访问 `/` 或 `/start.html` 同会话再调；脚本里用 cookie jar。

### T-16 POST 返回 403 `STATE_TOKEN_REQUIRED`
**原因**：写接口要求 `X-L05-Token`，值在 `GET /api/l05/bootstrap` 的 **`data.security.state_token`**（64 位 hex，注意不在 `settings` 里）。
**修复**：取 token 放进请求头，并带同源 `Origin`。只读 GET 不需要 token。实测 `POST /api/l05/action`（`action=execute`）成功后返回 `run_id/pid`。

### T-17 网页点“批准”返回 410 `MANUAL_CLI_REQUIRED`
**原因**：设计如此——审批/执行/修复/取消只能在本机 CLI 完成。
**修复**：按页面给出的命令在本机终端执行（例：`.\.venv\Scripts\python.exe -m agenthub_projects approve <ticket> --approver <name>`，在程序根运行）。实测批准成功输出 `授权已更新：active`。

### T-18 Local 跑完了，但“任务”页是 0 条
**原因**：任务中心只聚合 N02 账本；MCP `dispatch_batch` 直接调 Controller，不写 N02 账本。实测工程 6/6 完成，`/api/taskcenter/overview` 仍 `total: 0`。
**处理**：看首页/项目页的执行结果或 `agenthub.cmd report --project <路径>`。实测从首页“执行当前项目”（`POST /api/l05/action`）触发的 Local 6/6 完成后，任务页同样不出现记录——两条入口都不写 N02 账本。需要任务中心记录时，走 N02 计划→审批→执行链路；v0.4.0 的任务页暂无 Controller 运行分区。

### T-19 `agenthub.cmd report` 报的是别的工程
**原因**：不带 `--project` 时取项目列表第一个（实测是 `s03_pricekit-clean_…`）。
**修复**：`agenthub.cmd report --project "<DATA_ROOT>\projects\demo"`。

## 浏览器工作空间

### T-20 S05 启动报 `BROWSER_LAUNCH 未找到可复用的 K06 浏览器适配器`
**原因（已修）**：候选路径算成了 `modules/s05_browser_workspace/tools/browser`，而包内实际在 `<程序根>/tools/browser`。实测 `src/adapter.mjs`、`playwright-core` 都在，只是没被找到。
**临时修复**：

```powershell
$env:AGENTHUB_BROWSER_WS_K06_ROOT = "<AGENTHUB_ROOT>\tools\browser"
```

**根治**：应用 `patches/0005`；之后无需该变量，27/27 步通过。

### T-21 浏览器演示失败但没有报错细节
看 `<数据根>\s05\var\logs\ui-window.log`；无头演示的 JSON 里 `steps[].ok=false` 的第一项就是失败点。不要按镜像名批量杀 `chrome.exe`。

## 客户端配置

### T-22 `mcp generate` 返回 `PROJECT_CONFIG_EXISTS_USE_MERGE`
**原因**：项目里已有 `.mcp.json`（`project_init` 会写）。
**修复**：加 `--merge`；补丁版响应里直接带 `next_command`。若返回 `MCP_SERVER_CONFLICT`，说明已有条目指向另一个安装，删掉该条目或把 `AGENTHUB_ROOT` 指向那个安装。

### T-23 WorkBuddy 返回 `NO_VERIFIED_PROJECT_MCP_FORMAT_FOR_THIS_CLIENT`
**原因**：v0.4.0 没有验证过 WorkBuddy 的项目级 MCP 格式，产品选择不猜。
**处理**：用 `EXAMPLES.md` 第 8 节的可移植 stdio JSON，手工填到 WorkBuddy 的自定义 MCP 入口；不要把它写成“已支持”。

### T-24 升级后 `doctor` 说配置缺失 / 要重跑向导
**原因**：`config.json` 在程序根，换目录升级会丢。
**修复**：升级前备份 `config.json`、`config\`、`first_run.receipt.json`，解压新目录后复制过去；数据根不要动。实测复制后 5 个项目、S03 目录、历史全部保留。
