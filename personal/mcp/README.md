# personal/mcp — AgentHub V1.0 个人版 MCP 与工具接入（E 组）

本目录提供**本地测试级**的工具发现、能力注册、调用适配、超时、错误处理与结果记录。
不访问正式赛事平台，不修改全局 MCP 配置，不读取真实凭据，不使用 Codex。

## 目录

```
personal/mcp/
├── gateway.py                  # discover() / invoke() 唯一实现
├── test_gateway.py             # 成功 / 超时 / BLOCKED 实测，退出码 0/1
├── TOOL_MATRIX.json/.md        # 工具、状态、证据、限制
├── README.md
├── sandbox/
│   └── sample.txt              # 只读测试样本
└── evidence/
    ├── sources.json            # 可复用来源文件 + SHA-256（只读调研）
    ├── invocations.jsonl       # 逐次调用记录（append-only）
    └── test_results.json       # 最近一次实测结果
```

## 快速使用

```python
import sys
sys.path.insert(0, r"<dev-root>\lab\agenthub_v1_personal\personal\mcp")
import gateway

tools = gateway.discover()                 # 只读项目级 config.example.json；缺失时仍返回本地工具
print([(t["tool_id"], t["status"]) for t in tools])

r1 = gateway.invoke("local.echo", {"text": "hello"})
r2 = gateway.invoke("local.read_local_file", {"path": "sample.txt"})
r3 = gateway.invoke("local.echo", {"text": "slow", "delay_seconds": 3}, timeout_seconds=1)
r4 = gateway.invoke("claim_task", {})      # BLOCKED + alternative，不执行

# r1/r2 -> status=SUCCESS；r3 -> status=TIMEOUT；r4 -> status=BLOCKED
```

`invoke` 的返回始终是一个 dict，至少包含 `status`、`tool_id`、`duration_ms`、`timestamp`、`timeout_seconds`。
错误场景返回 `error.code`；BLOCKED 场景返回 `blocker`、`reason`、`alternative`。

## 接口契约

| 函数 | 签名 | 行为 |
|---|---|---|
| `discover` | `discover(config_path: str \| None = None) -> list[dict]` | 返回内建 `VERIFIED_LOCAL` 工具 + 项目级配置声明的工具（外部工具一律 `BLOCKED`）。配置缺失/损坏时配置部分为空列表，不抛异常。 |
| `invoke` | `invoke(tool_id: str, arguments: dict, timeout_seconds: int = 10) -> dict` | 只对本地注册工具执行；未知/未授权工具返回 `BLOCKED`；超时 cooperative 取消；所有异常转为 `ERROR`；每次调用写入 `invocations.jsonl`。 |

状态语义：`VERIFIED_LOCAL`（已实测）、`BLOCKED`（不可用/未授权，含替代方案）、`SUCCESS`、`TIMEOUT`、`ERROR`。
未实测的外部能力一律标注"未实测/待验证"，不作为能力证据。

## 配置来源与只读边界

- 默认配置：`<dev-root>\lab\agenthub_v1_personal\config.example.json`（若 F 组尚未创建，优雅降级）。
- 支持结构：`mcpServers` / `servers` / `tools` / `mcp.servers` / `allowed_tools` / `mcp_required_tools`。
- `enabled: false` → `TOOL_DISABLED_IN_CONFIG`；含 `codex` 的 tool_id → `CODEX_DISABLED`；其余外部工具 → `REAL_CLIENT_NOT_VERIFIED`。
- 不读取 `.codebuddy/`、`.claude/`、全局 `settings.json` 等全局配置；不读取环境变量凭据或账号文件。

## 本地测试工具

| tool_id | 参数 | 限制 |
|---|---|---|
| `local.echo` | `text: str`, `delay_seconds?: number` | `text<=16384` 字符；`delay 0..5s`；无网络/无文件 |
| `local.read_local_file` | `path: str` | 仅 `personal/mcp/sandbox/` 内相对路径；拒绝绝对路径与 `..`；`<=64 KiB`；二进制转 base64 |

## 超时与错误处理

- 使用 `threading.Event`  cooperative 取消 + `Thread.join(timeout)`，跨平台、不阻塞主线程。
- `timeout_seconds` 合法范围 `0.05..60`，非法值返回 `ERROR / INVALID_ARGUMENT`，不静默吞掉。
- 不重试：任务预算要求"不无限重试"，超时即返回 `TIMEOUT`，由调用方决定是否重试。
- 证据写入失败也不会让 `invoke` 抛异常。

## 复用来源

`evidence/sources.json` 记录了只读调研过的文件及 SHA-256，包括：

- `ah_mcp_gateway_poc_v034/server.py` — 工具注册/校验/错误边界
- `ah_mcp_blackbox_suite/bbsuite/transport.py` — 超时与进程清理模式
- `ah_mcp_blackbox_suite/bbsuite/sandbox.py` — 最小权限沙箱与 SHA-256 校验
- `ah_mcp_blackbox_suite/bbsuite/contract.py` — 版本契约与 BLOCKED 语义
- `upstream/task28/ADAPTER_CAPABILITY_MATRIX.json/.md` — BLOCKED 原因
- `engine/configs/doubao_cli.json` — `allowed_tools` / `mcp_config_entry=NONE`

以上文件均**只读**，未修改。本实现不复制赛事任务语义，不复用任何真实凭据配置。

## 实测

```bash
cd <dev-root>\lab\agenthub_v1_personal
python personal/mcp/test_gateway.py
# 期望：10/10 通过，退出码 0；结果写入 evidence/test_results.json
```

覆盖路径：成功发现、配置缺失、配置驱动 BLOCKED、echo 成功、sandbox 读文件成功、路径穿越拒绝、
超时（1s 超时 / 3s 延迟）、未知工具 BLOCKED、非法参数、调用记录落盘。

## 与其他组协作

- F 组创建 `config.example.json` 后，本模块自动发现其中声明的工具；未授权的仍为 BLOCKED，不会自行执行。
- 其他组只需 `from gateway import discover, invoke`，无需了解内部沙箱或证据实现。
- 所有 BLOCKED 工具都带 `alternative`，上层可直接展示给用户，不需要自行拼装提示。

## 限制 / 待验证

- 未连接真实 MCP 客户端，未做真实 preflight；所有真实客户端能力为"未实测"。
- 不访问正式赛事平台；`claim_task` / `submit_result` 等保持 BLOCKED。
- 本网关不是生产级 MCP Server：仅本地测试工具通过 STDIO 之外的直接函数调用实现；
  真实 STDIO/JSON-RPC 桥接需另行授权与实测（可参考 `transport.py` 的模式，但当前未实现）。
