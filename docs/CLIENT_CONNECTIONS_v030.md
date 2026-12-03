# 客户端连接指引（v0.3.0-dev）

所有连接只指向安装树 `<AGENTHUB_ROOT>`，不指向任何实验目录。
本轮只准备模板与预览；未获批准前不替换任何现有配置。

## Claude Code（项目级 `.mcp.json`）

把 `config\project_mcp_v030.json` 复制到项目根并改名为 `.mcp.json`，保留文件里已有的
其他 `mcpServers`，只新增或替换 `agenthub-controller` 一项。

```powershell
$target = "<AGENTHUB_ROOT>\.mcp.json"
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
Copy-Item $target "$target.bak-$stamp"
Copy-Item "<AGENTHUB_ROOT>\config\project_mcp_v030.json" $target
claude mcp list
```

回滚：

```powershell
Copy-Item "<AGENTHUB_ROOT>\.mcp.json.bak-<stamp>" "<AGENTHUB_ROOT>\.mcp.json" -Force
```

## Codex（项目级 TOML 片段）

```toml
[mcp_servers.agenthub-controller]
command = "<AGENTHUB_ROOT>\\.venv\\Scripts\\python.exe"
args = ["-B", "-X", "utf8", "-u", "<AGENTHUB_ROOT>\\personal\\controller\\mcp_server.py"]
env = { AGENTHUB_APP_ROOT = "<AGENTHUB_ROOT>", AGENTHUB_DATA_DIR = "%LOCALAPPDATA%\\AgentHub\\v0.3.0-dev", AGENTHUB_RUNTIME_PROFILE = "dev", PYTHONPATH = "<AGENTHUB_ROOT>;<AGENTHUB_ROOT>\\src" }
```

如果当前 Codex 只读取用户级配置，先不要改；把片段作为待批准变更提交，批准后再合并。

## WorkBuddy

在 WorkBuddy 的 MCP 管理页新增一个 stdio 服务：

- 名称：`agenthub-controller`
- 命令：安装树 `.venv\Scripts\python.exe`
- 参数：`-B -X utf8 -u personal\controller\mcp_server.py`
- 环境：`AGENTHUB_APP_ROOT`、`AGENTHUB_DATA_DIR`、`AGENTHUB_RUNTIME_PROFILE=dev`、`PYTHONPATH`
- 工作目录：安装树根

不要启用自动启动，不要写入全局 MCP 列表。

## 豆包 CLI

- 入口：`%USERPROFILE%\AppData\Local\doubao_cli\app\current\doubao.exe`
- 版本：2.38.2
- 能力：只完成入口解析与 `--version` 探针；登录态未验证，文件写入与 shell 仍为未验证。
- 使用前必须走 Controller → L01 预算；当前在线配额为 0。

## OpenCode

保持冷却状态，不重新探测、不修改配置、不发起请求。

## DeepSeek

当前会话凭据只放在进程环境或临时会话脚本中，不写入仓库、不写入全局配置。
Q02 的凭据脚本只读取环境变量是否存在，不打印密钥值。

## 握手验证

```powershell
& ".\.venv\Scripts\python.exe" .\scripts\mcp_ping_controller.py --root (Get-Location).Path
```

期望 `productVersion=0.3.0-dev`，`appRoot` 等于安装树，`tools/list` 非空。
