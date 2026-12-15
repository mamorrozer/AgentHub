# AgentHub Leader 使用指南（V1.4.1 Personal）

本指南说明如何让 **Antigravity 对话界面（Leader）** 通过项目级 MCP 调度 AgentHub 的 Controller。所有路径都相对发行根，不包含开发机路径。

## 1. 架构分层

- **Leader**：Antigravity 主对话，负责目标拆解、关键决策与独立审查。Leader 不直接执行代码。
- **Controller（单一控制面）**：`personal/controller/`，通过 CLI 或项目级 MCP 读写项目 `.agenthub_personal/state.json`。任务 DAG、预算、冷却和状态只有这一份。
- **Worker**：`local`、`codex`、`doubao`、`antigravity`。普通实现/修复默认 Codex，确定性测试/构建默认 Local；不可用客户端由额度与熔断门禁快速拒绝。
- **Token-Saver（可选）**：`token_saver/token-saver.py`，三种后端 `antigravity_native` / `agenthub` / `hybrid`，复用同一个 Controller，不建第二套调度。

## 2. 项目级 MCP 接入

在发行根执行（把 `<项目路径>` 换成你的工程目录）：

```powershell
& '<发行根>\.venv\Scripts\python.exe' -B -X utf8 -c `
  "from personal.controller import task45_tools; task45_tools.write_project_mcp_config(r'<项目路径>')"
```

只写 `<项目路径>\.agents\mcp_config.json`，不修改全局 `~/.gemini/config/mcp_config.json`。

MCP 工具共 18 个：`agenthub_list_projects`、`agenthub_project_locate`、`agenthub_project_init`、`agenthub_read_project`、`agenthub_read_memory`、`agenthub_create_task`、`agenthub_dispatch_batch`、`agenthub_get_status`、`agenthub_get_status_batch`、`agenthub_get_artifacts`、`agenthub_get_execution_evidence`、`agenthub_cancel`、`agenthub_resume`、`agenthub_reconcile`、`agenthub_summarize`、`agenthub_sessions`、`agenthub_memory_handoff`、`agenthub_client_capabilities`。

## 3. Leader 常用 CLI

在发行根执行：

```powershell
$py = "<发行根>\.venv\Scripts\python.exe"

# 1. 项目与客户端真实能力
& $py -m personal.controller.cli --json projects
& $py -m personal.controller.cli --json capabilities

# 2. 初始化并从目标创建 DAG
& $py -m personal.controller.cli --project projects/my_app --json init --goal "实现并测试模块"
& $py -m personal.controller.cli --project projects/my_app --json create --goal "实现并测试模块" --mode balanced --auto-assign

# 3. 预览精简交接包（只含契约、文件哈希引用和摘要）
& $py -m personal.controller.cli --project projects/my_app --json handoff --step STEP-02

# 4. 派发并等待；批量派发受 max-concurrent 限制
& $py -m personal.controller.cli --project projects/my_app --json dispatch --wait --timeout 360
& $py -m personal.controller.cli --json batch-dispatch --projects projects/app1 projects/app2 --max-concurrent 2

# 5. 状态、产物、执行证据、Session
& $py -m personal.controller.cli --project projects/my_app --json status
& $py -m personal.controller.cli --project projects/my_app --json artifacts --content
& $py -m personal.controller.cli --project projects/my_app --json sessions

# 6. 取消、对账、修复、恢复
& $py -m personal.controller.cli --project projects/my_app --json cancel
& $py -m personal.controller.cli --project projects/my_app --json reconcile --step STEP-03 --reason "已核实未写入产物"
& $py -m personal.controller.cli --project projects/my_app --json repair --step STEP-02 --prompt "按契约修复边界异常"
& $py -m personal.controller.cli --project projects/my_app --json resume --wait
```

## 4. Token-Saver 混合后端

把 `token_saver` 目录随发行包一起使用，不要改回开发机路径。示例中的路径替换为发行根下的真实位置：

```python
run_workflow(
    ScriptPath=r"<发行根>\token_saver\token-saver.py",
    Cwd=r"<项目路径>",
    Description="Hybrid Token-Saver + AgentHub",
    Args={
        "task": "实现并测试模块",
        "workdir": r"<项目路径>",
        "mode": "balanced",
        "execution_backend": "hybrid",
        "external_workers": ["doubao", "local", "antigravity"],
        "acceptance_criteria": ["所有单元测试通过"],
        "verify_commands": ["python -m unittest discover -s tests -q"],
        "criteria_checks": {"所有单元测试通过": ["python -m unittest discover -s tests -q"]},
    },
)
```

## 5. 硬性边界

- 不自动购买额度，不读取或提取凭据，不修改系统级环境或全局 MCP 配置。
- `UNCERTAIN` / `UNKNOWN` 永不自动重放，必须显式 `reconcile`。
- Token、价格与剩余额度只在客户端真实返回时记录；否则保持 `"UNKNOWN"`。
- 额度门禁默认：Codex `execute=1`、Antigravity `execute=0`、Local 不限额。需要在线模型时由用户自行在 `config/quota_policy.json` 明确放开。
- Antigravity 新增真实 Worker 测试预算为 0；不要用真实模型验证适配器。
