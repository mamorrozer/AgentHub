# Codex 作为 AgentHub Leader

本地 Controller MCP 与具体 Leader 客户端无关。将下面配置加入工作项目的 `.codex/config.toml`，把路径替换为实际发行目录和 Python 路径；Windows 路径在 TOML 中用正斜杠。只配置本项目，先确认项目为受信任项目。

```toml
[mcp_servers.agenthub-controller]
command = "C:/path/to/python.exe"
args = ["-B", "-X", "utf8", "C:/path/to/AgentHub/personal/controller/mcp_server.py"]
```

重新载入项目配置后，先列出工具并使用 `agenthub_read_project`、`agenthub_read_memory` 读取有限上下文。有现成计划时使用 `agenthub_create_task` 的 `specs`，然后 `agenthub_dispatch_batch`、`agenthub_get_status` 和 `agenthub_get_artifacts`。优先 Local；用实际状态确认测试和产物，失败再读取必要日志。任务处于 UNCERTAIN 时先核查并 reconcile，禁止自动重放。

Codex 作为 Leader 时，普通任务不应递归启动 Codex Worker；确需 Worker 的任务仍须项目授权、预算、明确模型与推理档。模型认证、订阅、价格、运行结果分别核实，配置启用不代表已实测。`leader/AGENTS.md` 中的叶子 Worker 规则禁止其继续创建和派发任务。

本说明不代表本机已完成实时模型测试；离线 MCP 回归只能证明本地协议与 Local 流程。
