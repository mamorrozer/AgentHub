# AgentHub 使用示例（v0.4.0-preview）

所有“实测”块都来自 `evidence/mcp_*.json` 的原始响应，仅做字段截断；标注“示意”的块只展示语法，不作为产品能力声明。
示例中的 `<AGENTHUB_ROOT>\...` 是通用化路径；响应里的路径已替换成通用形式，其余字段、耗时与错误码保留隔离环境原值。

## 1. 从零安装（PowerShell，实测 36.8 s 建 venv）

```powershell
$env:AGENTHUB_DATA_DIR = "<DATA_ROOT>"     # 必须显式、绝对、独立于安装目录
$env:AGENTHUB_PANEL_PORT = "8765"
cd <AGENTHUB_ROOT>
.\install.cmd
.\wizard.cmd --client local --mode offline       # 不要直接双击 wizard，非交互会等输入
.\agenthub.cmd start
```

实测：`install.cmd` 输出 `[DONE] AgentHub installed at …`，末尾 `[NEXT] start.cmd`；`wizard.cmd` 0.9 s 写出 `config.json`；`start` 12 s 内 `http://127.0.0.1:8765/start.html` 可访问。

## 2. 项目：新建（安全路径）

```powershell
$proj = "$env:AGENTHUB_DATA_DIR\projects\demo"
.\.venv\Scripts\python.exe -m agenthub_n03 mcp generate --client claude-code --project-dir $proj
```

MCP 里：

```json
{"tool": "agenthub_project_init",
 "arguments": {"project": "<DATA_ROOT>/projects/demo",
               "goal": "给价格模块补一个折扣顺序回归用例"}}
```

实测返回（244 ms）：

```json
{"ok": true, "already_initialized": false,
 "project": "D:\\AgentHub\\data\\projects\\demo"}
```

随后项目自动获得默认 6 步 Local 计划（`read_project` 显示 `{"PENDING":6,"total":6}`）。

## 3. 项目：导入已有代码（推荐 CLI）

```powershell
cd <AGENTHUB_ROOT>
.\agenthub.cmd import D:\work\pricekit --mode copy --name pricekit
```

实测输出：`已导入（copy） · path: projects/imp_<源目录名>`（本次源目录是 `pricekit-clean`，故为 `imp_pricekit-clean`）。`--name` 只改显示名，不改目标目录名。

`--mode copy` 把仓库复制到 `<数据根>/projects/`，源目录只读；`register` 只登记已有状态目录。控制台“项目 → 导入”等价：先 `scan-preview`/`import-plan` 生成 `token`，再 `import-apply`，实测两步都 200，生成 `prj_…` 与 `read_only` 授权。

**不要**直接对仓库执行 `project_init`：实测它把原 4 个文件的仓库变成 20 个，并让后续控制台导入报：

```json
{"code": "E_IMPORT_CONFLICT",
 "error": "源目录存在与 AgentHub 元数据冲突的文件: inputs/goal.md, inputs/contract.md"}
```

## 4. Local 首次任务（真实 6 步，5.9 s）

```json
{"tool": "agenthub_dispatch_batch",
 "arguments": {"project": "<DATA_ROOT>/projects/demo",
               "wait": true, "timeout": 300}}
```

实测（截断）：

```json
{"ok": true, "run_id": "CTL-1796295114", "finished": true,
 "status": {"COMPLETED": 6, "total": 6},
 "summary": {"all_completed": true, "artifacts_verified": 9, "artifacts_total": 9,
             "telemetry": {"model_requests": 0, "local_launches": 6,
                           "total_duration_seconds": 2.753, "tokens": "UNKNOWN"}}}
```

Local 产物：`inputs/requirements.json` → `src/calc.py` → `tests/test_calc.py` → `results/test_results.json` → `results/review.json` → `results/FINAL_DELIVERY.md`。

> Local 的 `implement` 角色写的是**固定计算器示例**，不写你的业务代码。真实工程用 Codex/Antigravity。

## 5. 自己声明计划：会遇到的真实错误

```json
{"tool": "agenthub_create_task",
 "arguments": {"project": "<DATA_ROOT>/projects/demo",
               "specs": [{"step_id": "STEP-01", "role": "implement", "agent": "local",
                          "title": "实现", "depends_on": [],
                          "expected_artifacts": ["src/calc.py"]}]}}
```

实测（同类 6 步 `specs` 调用，5.7 s）：

```json
{"ok": false, "error": {"code": "CONTROLLER_ERROR",
  "message": "PermissionError: CAPABILITY_MISSING: local cannot satisfy code"}}
```

原因：`local` 的能力是 `text/file_write/run/review/deterministic`，没有 `code`。两种可用路径：
1. 不传 `specs`，用 `project_init(goal)` 自带的 6 步计划；
2. 声明 `agent=codex/doubao/opencode/antigravity`（需已安装+已验证+有预算；默认全关）。

## 6. 查询与证据

```json
{"tool": "agenthub_get_execution_evidence",
 "arguments": {"project": "<DATA_ROOT>/projects/demo",
               "step_id": "STEP-04", "attempt": 1, "kind": "summary"}}
```

实测（补丁后，29.5 ms）：

```json
{"ok": true, "step_id": "STEP-04", "attempt": 1,
 "record": {"schema": "agenthub.h05.local-evidence/1", "status": "RESULT_READY",
            "reason_code": "OK",
            "artifacts": [{"path": "results/test_results.json",
                           "sha256": "623351e6…", "verified": true}],
            "evidence_ref": "local-evidence://RUN-STEP-04-01-d4081ea5…"}}
```

## 7. Claude Code 项目级配置（生成 + 合并）

```powershell
$env:AGENTHUB_DATA_DIR = "<DATA_ROOT>"
.\.venv\Scripts\python.exe -m agenthub_n03 mcp generate --client claude-code --project-dir "<DATA_ROOT>\projects\demo"
# 已存在 .mcp.json 时：
.\.venv\Scripts\python.exe -m agenthub_n03 mcp generate --client claude-code --project-dir "<DATA_ROOT>\projects\demo" --merge
```

实测：首次生成 `status=WRITTEN`，`env` 含 `PYTHONPATH`、`PYTHONUTF8`、`AGENTHUB_DATA_DIR`；再次生成 `REFUSED / PROJECT_CONFIG_EXISTS_USE_MERGE`（补丁会附 `next_command`）。

## 8. WorkBuddy（未验证格式，人工配置）

v0.4.0 实测返回：

```json
{"status": "UNSUPPORTED",
 "reason": "NO_VERIFIED_PROJECT_MCP_FORMAT_FOR_THIS_CLIENT"}
```

可移植的 stdio 片段（交给 WorkBuddy 的“自定义 MCP / stdio 服务”入口，若客户端支持）：

```json
{
  "name": "agenthub-controller",
  "command": "D:\\AgentHub\\app\\.venv\\Scripts\\python.exe",
  "args": ["-u", "D:\\AgentHub\\app\\personal\\controller\\mcp_server.py"],
  "env": {
    "PYTHONPATH": "D:\\AgentHub\\app",
    "PYTHONUTF8": "1",
    "AGENTHUB_DATA_DIR": "D:\\AgentHub\\data"
  }
}
```

## 9. 授权（网页只发申请，本机批准）

```powershell
# 1) 控制台“项目 → 文件权限”生成 ticket（实测 requires_local_approval=true）
# 2) 真实终端批准：
cd <AGENTHUB_ROOT>
.\.venv\Scripts\python.exe -m agenthub_projects approve 3ff1838953c4e931 --approver <你的名字>
```

实测输出：`授权已更新：active` / `K07 revision：db5a075669b2b610b731c835，工程数：1`。
网页 POST `approve` 实测 `410 MANUAL_CLI_REQUIRED`——这是设计，不是 bug。

## 10. 停止、更新、恢复配置

```powershell
.\agenthub.cmd stop          # 实测立即返回“已停止”
.\agenthub.cmd update-check  # 只列保护清单，不执行升级
```

升级实测（模拟“换程序目录、保留数据根”）：
1. 解压新版本到 `app_next`（9.2 s）；
2. `install.cmd`；
3. 把旧 `config.json`、`first_run.receipt.json` 复制到新目录（否则要重跑 wizard）；
4. 用同一 `AGENTHUB_DATA_DIR` 启动 → 5 个项目、S03 目录 1 个工程、历史全部保留。

## 11. 独立浏览器工作空间

```powershell
cd <AGENTHUB_ROOT>\modules\s05_browser_workspace
<AGENTHUB_ROOT>\.venv\Scripts\python.exe -m agenthub_browser_workspace demo --headless
```

修复前：`BROWSER_LAUNCH 未找到可复用的 K06 浏览器适配器`（即使 `tools/browser` 在包内）。
修复后：27/27 步通过，5.9 s，截图写到 `modules/s05_browser_workspace/evidence/demo-shots/browser-final.jpg`。

## 12. 错误响应对照（实测）

```text
# 用 list_projects 返回的 path 直接查询
{"tool":"agenthub_read_project","arguments":{"project":"projects/v08-demo"}}
→ isError=true, {"ok":false,"status":"NOT_INITIALIZED",
                 "project":"...\\_install\\AgentHub_v0.4.0-preview\\projects\\v08-demo",
                 "next_action":"pass the absolute project path ..."}
```

响应里的 `project` 是**服务端真实解析结果**，用它判断“到底找错了哪里”，比读文档快。
