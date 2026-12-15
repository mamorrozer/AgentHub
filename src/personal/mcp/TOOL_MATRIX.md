# AgentHub V1.0 personal — MCP 工具矩阵（E 组）

状态：**本地测试版**。本矩阵只陈述已在本机实测的能力，未实测项一律标注"未实测/待验证"。

## 接口

```python
from personal.mcp.gateway import discover, invoke

discover(config_path: str | None = None) -> list[dict]
invoke(tool_id: str, arguments: dict, timeout_seconds: int = 10) -> dict
```

- `discover` 只读项目级 `<dev-root>\lab\agenthub_v1_personal\config.example.json`。文件缺失或无效时配置部分返回空列表，不抛异常；内建本地工具仍返回。
- `invoke` 对所有异常做结构化捕获，返回 `SUCCESS / TIMEOUT / ERROR / BLOCKED` 之一；不可用工具必带 `blocker`、`reason`、`alternative`。
- 绝不修改全局 MCP 配置，不读真实凭据，不访问正式赛事平台，不无限重试。

## 状态定义

| 状态 | 含义 |
|---|---|
| `VERIFIED_LOCAL` | 本地工具，已实测通过（见 `evidence/test_results.json`） |
| `BLOCKED` | 不可用/未授权，不执行，必须给替代方案 |
| `PENDING_VERIFICATION` / "未实测" | 仅声明存在，无能力证据 |
| `ERROR` / `TIMEOUT` | 参数错误或超时，已结构化捕获 |

## 工具清单

| tool_id | 状态 | 验证情况 | 主要限制 | 替代方案 |
|---|---|---|---|---|
| `local.echo` | VERIFIED_LOCAL | 实测通过 | 仅文本回显，`delay_seconds<=5` | — |
| `local.read_local_file` | VERIFIED_LOCAL | 实测通过 | 仅 `sandbox/` 内相对路径、只读、`<=64 KiB` | — |
| `external.fetch_profile` | BLOCKED | 未实测（配置示例） | `REAL_CLIENT_NOT_VERIFIED` | local.echo / local.read_local_file |
| `claim_task` / `get_task` / `report_progress` / `submit_result` / `release_task` | BLOCKED | 未实测 | `REAL_CLIENT_NOT_VERIFIED`；不访问正式平台、不伪造提交 | 本地 VERIFIED_LOCAL 工具 |
| `codex.run` | BLOCKED | 策略禁用 | `CODEX_DISABLED` | 不得绕过禁用策略 |
| `opencode-cli-adapter` / `doubao-cli-adapter` | BLOCKED | 未实测（TEST_ONLY） | `REAL_PREFLIGHT_NOT_RUN`，最多 1 次启动、禁止重试 | 本地 VERIFIED_LOCAL 工具 |
| `workbuddy-acp` | BLOCKED | 未实测 | `ACP_INITIALIZE_UNPROVEN` | 等待真实 initialize 证据 |
| `workbuddy-manual` | BLOCKED | 未实测 | `NO_VERIFIED_TERMINAL_SESSION_CONTRACT` | 人工流程需单独授权 |
| `disabled.tool` | BLOCKED | 配置禁用 | `TOOL_DISABLED_IN_CONFIG` | 配置方启用后再试 |

完整字段（schema、证据、限制、blocker）见 `TOOL_MATRIX.json`。

## 实测结果

`python personal/mcp/test_gateway.py` → 10/10 通过，退出码 `0`。

覆盖：默认发现、配置缺失优雅降级、配置工具自动 BLOCKED、本地 echo 成功、sandbox 读文件成功、路径穿越拒绝、1s 超时（`delay_seconds=3`）、未知工具 BLOCKED、非法参数不抛异常、调用记录落盘。

证据：

- `evidence/test_results.json` — 用例明细与退出码
- `evidence/invocations.jsonl` — 逐次调用记录（含 SUCCESS / TIMEOUT / BLOCKED / ERROR）
- `evidence/sources.json` — 复用来源文件与 SHA-256（只读调研，未修改来源）

## 安全边界

1. 本地工具运行在 `personal/mcp/sandbox/`，拒绝绝对路径与 `..` 穿越。
2. 外部工具只做能力发现与 BLOCKED 标注，不拉起进程、不发网络请求。
3. 调用记录对 token/password/cookie/api_key 等字段做脱敏。
4. 未获得授权前，所有真实客户端与赛事平台动作均为 BLOCKED；未实测项不得作为能力证明。
