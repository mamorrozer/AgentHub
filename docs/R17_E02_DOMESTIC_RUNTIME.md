# R17-E02 — Domestic Agent Runtime Integration

- 日期：2026-12-15（GMT+8）
- 分支：`r17/e02-domestic-runtime`
- worktree：`dev/r17-e02-domestic-runtime`
- 基线：`r17-d01-rc` @ `c2edd6de5f4a09859710035ccd803cec22b6710c`
- 性质：**SYNTHETIC 协议级验收**。未调用真实 Provider、未修改账户或生产预算、未 push、公开默认保持 `disabled / NOT_PROVEN`。
- 解释器：CPython 3.12.10；测试数据根使用独立目录，不复用用户真实数据。

## 0. 结论（先读）

| 项 | 结论 |
|---|---|
| `Invocation.prepare` / `WorkerExecutor._request` 是否仍只认 codex、antigravity-cli | **PASS（已移除客户端硬编码）**。目标先经统一执行资源解析，Codex/AGY 走原有分支，其他客户端按 adapter 声明进入统一路径 |
| WorkBuddy CN Headless 是否成为一等 Agent Runtime | **PASS（测试宿主）**。`workbuddy-cn` 已注册 L01，可复用 Broker、AuthorityGate、WorkerExecutor、delivery、budget；真实模式仍被宿主授权与 `COST_BOUNDARY_UNKNOWN` 拦截 |
| WorkBuddy CN HTTP 是否只能做 Model-only | **PASS**。`execution_form=model_only`、`supports_agent_file_edit=false`；派发时 `expected_artifacts` 必须为空，结果只允许文本/结构化 JSON，项目树不产生新文件 |
| DeepSeek 是否被硬编码为可执行 | **否**。只新增声明：`enabled=false`、`real_status=NOT_PROVEN`、预算/额度 UNKNOWN；派发闭合为 `BLOCKED`，0 次模型请求 |
| 豆包是否被提升为自动执行 | **否**。Catalog 可发现，但 `executable=NO`、`execution_verified=NO`，仍不可自动派发 |
| 四类执行资源是否严格区分 | **PASS**。`AGENT_RUNTIME`、`MODEL_ONLY`、`MANUAL_HANDOFF`、`LOCAL` 由 adapter 声明字段推导，不按 client 名分支 |
| Leader 真实 MCP 入口是否走通全链路 | **PASS（SYNTHETIC）**。`ah_execution_resources → ah_authorize_check → ah_dispatch_task → ah_task_status` 经真实 MCP stdio 协议完成；证据来自合成服务器/桩进程 |
| Codex / AGY 兼容性 | **PASS**。两者继续走原有授权、租约、预算与执行分支；R17 全量回归通过 |
| 真实 Provider 调用 / 真实账户验证 | **NOT_RUN**。本轮不具备也不声称具备真实计费、额度、model_id 的授权证据 |

## 1. 原问题

侦察确认了四个彼此独立的断点：

1. `src/agenthub_orchestration/mcp_runtime.py` 的 `Invocation.prepare` 以客户端白名单判断可执行性，非 `codex` / `antigravity-cli` 直接 `RESOURCE_NOT_READY`。这使已完成的 WorkBuddy CN 成果无法进入统一 MCP。
2. `WorkerExecutor._request` 同样把 owner 执行路径写死为上述两者，新增国产 Runtime 必须改核心分支。
3. `l01.registry.canonical("workbuddy-cn")` 会把 CN 身份折叠进旧手工桶 `workbuddy`，导致区域、凭据、配额与授权链错位。
4. WorkBuddy CN 只有独立 descriptor / HTTP adapter，没有进入 L01 Registry、统一 binding 快照和 MCP 工具面。

因此本轮没有继续增加 `if client == ...`，而是把“资源是什么、能做什么、是否获授权”拆成三层。

## 2. 架构

### 2.1 声明层：adapter 能力是唯一事实源

`src/agenthub_model_router/resource_binding.py` 的 `_merged_clients()` 合并以下文件，重复键且内容不一致时直接报错，不做 last-writer-wins：

| 文件 | 作用 |
|---|---|
| `adapters/client_integration/configs/clients.json` | 既有 Codex / AGY / 豆包 / WorkBuddy 手工通道声明 |
| `adapters/client_integration/configs/workbuddy-cn.service.json` | WorkBuddy CN Headless Agent Runtime 声明 |
| `adapters/client_integration/configs/workbuddy-cn-http.service.json` | WorkBuddy CN HTTP Model-only 声明 |
| `adapters/client_integration/configs/domestic_runtimes.json` | DeepSeek 等国产 Runtime 的声明入口 |

`build_bindings()` 输出新增 `adapters` 快照；每个 binding 的 `agent_runtime` 新增：

- `adapter_kind`
- `execution_form`
- `supports_agent_file_edit`
- `manual_handoff`
- `handoff`
- `owner_preflight`
- `authorization_mode`
- `adapter_execution_tier`
- `cost_boundary`
- `adapter_config`

缺字段保持 `None`，不默认成“可执行”。

### 2.2 解析层：发现、选择、解析

新模块 `src/agenthub_orchestration/execution_resources.py`：

| 函数 | 职责 | 关键约束 |
|---|---|---|
| `discover(snapshot)` | 列出所有有模型绑定的资源和仅有 Runtime 声明的未绑定资源 | 输出 readiness、class、reasons、cost_boundary；不启动进程、不消耗额度 |
| `select(...)` | 按 class / client / model / service 精确选择 | 多候选返回 `RESOURCE_AMBIGUOUS`，不猜 |
| `resolve_execution_resource(...)` | 先跑既有 `resolve_binding`，再叠加执行类边界 | 不放松任何 A02 级别；`MANUAL_HANDOFF` 直接拒绝；`MODEL_ONLY` 禁止文件产物；`AGENT_RUNTIME` 必须显式声明 `supports_agent_file_edit=true`；真实模式要求宿主授权与已验证费用边界 |

解析顺序固定为：

```
declaration -> build_bindings snapshot -> discover/select
            -> resolve_binding (A02 levels)
            -> execution-class boundary
            -> host authorization / cost boundary
            -> dispatch
```

### 2.3 四类执行资源

| 类 | 判定来源 | 允许的行为 | 明确禁止 |
|---|---|---|---|
| `AGENT_RUNTIME` | `execution_form=agent_runtime`，或声明具备文件编辑能力 | 通过宿主 Broker 修改工程文件、产出 artifacts | 无文件编辑能力时不得冒充 |
| `MODEL_ONLY` | `execution_form=model_only` 或 `supports_agent_file_edit=false` | 返回文本 / 结构化 JSON；写宿主证据报告 | 声明项目产物、修改项目树 |
| `MANUAL_HANDOFF` | `execution_form=manual_handoff/manual`，或手工 handoff 声明 | 返回 `MANUAL_REQUIRED`，提示人工步骤 | 启动进程、派发模型任务 |
| `LOCAL` | `adapter_kind=local/local-deterministic` | 确定性本地执行 | 消耗模型额度、冒充模型执行 |

判定优先级写在 `execution_class()` 中：`model_only` → `agent_runtime` → 手工 handoff → `supports_agent_file_edit=false` → `manual_handoff`/`handoff` → `local`。声明缺失时不会自动升级为“已验证”。

### 2.4 统一 MCP 工具面

`src/agenthub_workers/agenthub_mcp.py` 新增只读发现工具：

```text
ah_execution_resources
  project           目标工程
  execution_class   可选过滤：AGENT_RUNTIME / MODEL_ONLY / MANUAL_HANDOFF / LOCAL
  client_id         可选过滤
  include_unbound   是否包含只有 Runtime 声明、尚无模型绑定的资源
```

返回 `agenthub.mcp.execution-resources/1`，含 `resources`、`counts`、`public_defaults`、`model_requests: 0`。

`ah_authorize_check` 与 `ah_dispatch_task` 的 `provider` 从固定枚举改为字符串；新增 `execution_class`、`service_id`、`output_schema`；`expected_artifacts` 允许空数组；`task_kind` 增加 `analysis`。

路由规则：

- `provider` 为 `codex` / `antigravity-cli` 且未显式给 `execution_class`/`service_id`：走原有 legacy 分支，行为不变。
- 其他 provider，或显式带 `execution_class`：走 `_handle_ah_dispatch_unified`。
- 统一分支先解析目标，再调用 `_authorize_unified`；未授权直接闭合，`model_requests=0`。
- `ah_task_status` 复用原有 run 状态文件，统一派发写入同一 `run_id` 记录。

### 2.5 WorkBuddy CN Agent Runtime

- `src/l01/registry.py` 新增独立 `ClientSpec`：`client_id=workbuddy-cn`、`adapter_id=workbuddy-cn-headless-adapter`、adapter 模块 `agenthub_workers.adapters.workbuddy_headless`、类 `WorkBuddyHeadlessAdapter`。
- `canonical()` 对 `workbuddy-cn` 精确返回自身，不再折叠到旧 `workbuddy`；同时登记 alias 与 `create_adapter` 分支。
- `runtime_probe.ALLOWED` 增加 `workbuddy-cn`，使测试/宿主可对其做受控探测。
- 执行仍走既有 `Broker → AuthorityGate → WorkerExecutor → delivery → budget`，没有新建第二套执行器。
- 测试模式通过 worker profile 的显式 `test_auth` 合成 auth fact；该字段只在 `test_only: true` 时生效，真实 profile 不读取。
- 真实模式仍要求宿主 `host_authorization.agent_runtime=true`，且 `cost_boundary.required=true` 时状态必须为 `VERIFIED`；否则 `COST_BOUNDARY_UNKNOWN`。

### 2.6 WorkBuddy CN HTTP Model-only

- 新模块 `src/agenthub_orchestration/model_only.py`：`ModelOnlyExecutor`。
- 新模块 `src/agenthub_workers/model_only_runtime.py`：`WorkBuddyHttpModelOnlyPort`，桥接既有 `WorkBuddyHttpModelAdapter`。
- 约束：
  - 任务 `expected_artifacts` 必须为空；非空直接 `MODEL_ONLY_FILE_EDIT_FORBIDDEN`。
  - 只允许一次 bounded launch，`max_launches=1`，禁止重试。
  - 结果必须是 `agenthub.model-only-result/1`；结构化输出或非空文本二者至少一个。
  - `client_report.json` 写入宿主状态目录，作为证据，不写入项目树。
  - artifact 校验 SHA-256 与字节数；usage 只有在报告给出非负整数时才标 `MEASURED`，且 `evidence_ref` 必须绑定证据文件。
  - 缺少有效报告、artifact 或结构化结果时 `FAILED` / `UNCERTAIN`，不伪造成功。

### 2.7 Manual / Local

- Manual 资源可以出现在发现结果中，但解析直接返回 `MANUAL_ONLY` / `MANUAL_REQUIRED`，不启动进程。
- Local 资源只被分类和提示；本轮不新增本地执行器，避免与 E03/E04 的宿主职责重叠。

## 3. 安全边界

| 边界 | 实现 |
|---|---|
| 发现不等于授权 | `discover()` 只读；`ah_execution_resources` 固定 `model_requests=0` |
| HTTP 模型不得冒充文件编辑 Agent | Model-only 声明 `supports_agent_file_edit=false`；非空 artifacts 直接拒绝 |
| 不猜真实 model_id / 额度 / 费用 | WorkBuddy 仅用 `client-default` 合成哨兵；DeepSeek/豆包声明 `UNKNOWN`；公开默认不写真实账户数据 |
| WorkBuddy 费用边界 | 两个 descriptor 均 `cost_boundary.required=true`、`status=UNKNOWN`；真实模式保持 `COST_BOUNDARY_UNKNOWN` |
| 宿主授权默认关闭 | `mcp_runtime.host_authorization()` 默认 `agent_runtime=false`、`model_only=false`；默认无 model-only 传输端口 |
| 真实模式不靠调用方布尔值 | 费用边界与授权来自宿主 snapshot / 受控配置，不解析任务 JSON 里的自述 |
| 产物验收 | Agent Runtime 仍走原有 `expected_artifacts` 校验；Model-only 只验收宿主报告哈希 |
| 公开默认 | WorkBuddy CN/HTTP `enabled=false`、`real_mode=false`、`real_status=NOT_PROVEN`；DeepSeek 同样禁用；豆包 catalog 不自动执行 |

公开默认快照仍是 7 个模型服务绑定（4 个 AGY、1 个 Codex、1 个 DeepSeek、1 个豆包）；WorkBuddy CN 两条路线以未绑定 Runtime 形式出现，只有显式模型绑定（测试宿主或未来经过验证的宿主配置）才会进入可派发状态。

## 4. 验收

### 4.1 命令

```powershell
$env:AGENTHUB_DATA_DIR = "<data-root>"
$env:PYTHONPATH = "<repo-root>"
& "<python312>" -m unittest tests.test_r17_e02_domestic_runtime -v
& "<python312>" -m unittest tests.test_r17_e02_execution_resources -v
& "<python312>" -m unittest discover -s tests -t .
```

### 4.2 协议级 E2E：`tests/test_r17_e02_domestic_runtime.py`

测试宿主 `tests/e02_runtime_host.py` 通过真实 MCP stdio 启动，使用合成 snapshot、loopback HTTP 服务器与桩 CLI；只有 `workbuddy-cn` / `workbuddy-cn-http` 被标记为 test-only。

| 用例 | 覆盖 | 结果 |
|---|---|---|
| `test_discovery_exposes_all_classes_without_execution` | 发现四类资源、readiness、0 请求 | PASS |
| `test_agent_runtime_dispatch_status_and_artifact` | WorkBuddy CN Agent Runtime 授权检查 → dry-run → 派发 → `RESULT_READY` → `out.txt` 验收 → `ah_task_status` | PASS |
| `test_model_only_returns_structured_result_without_project_edit` | HTTP Model-only 授权检查 → 返回 `{"answer":42}`，项目根无新文件，`client_report.json` 为证据 | PASS |
| `test_deepseek_and_manual_fail_closed` | DeepSeek `BLOCKED`、Manual `MANUAL_REQUIRED`，均 0 请求、无 `out.txt` | PASS |

### 4.3 纯 resolver 单测：`tests/test_r17_e02_execution_resources.py`

6 个用例全部通过：声明驱动分类、公开默认不可执行、费用边界未知阻断真实派发、Model-only 禁止项目产物、缺少文件编辑事实的 Agent Runtime 被拒绝、Manual 永不启动。

### 4.4 回归

- R17 全部 18 个 `test_r17_*.py` 模块：**190 tests OK**。
- 全量 `unittest discover -s tests -t .`：**1187 tests，4 failures + 3 errors，10 skipped**。7 个失败均为本机环境前置缺失，不是 E02 逻辑失败：5 个要求仓库 `.venv`（`test_ae05_n03_mcp_clients` 3 个、`test_p03_usability` 2 个），2 个要求 `tools/browser/node_modules`（`test_final_packaging`、`test_v053_mcp_ergonomics`）。
- 工具面断言同步为 10 个工具，新增 `ah_execution_resources`。

## 5. 兼容性

- Codex / AGY 的 `provider`、授权检查、owner preflight、租约、预算、legacy dispatch 分支未改语义；仅将“是否走统一解析”的判断放在 provider/`execution_class` 入口。
- `ah_authorize_check` 对 `codex` / `antigravity-cli` 且无新参数时继续调用原 `inspect_project_authorization`。
- 原有 `tests/test_r17_b02_stdio.py`、`tests/test_r17_d03_workbuddy_final.py`、`tests/test_r17_workbuddy_dual_channel.py` 等 R17 回归全部通过。

## 6. 已知限制与后续

1. **真实 Provider 未验证**：本轮未调用 WorkBuddy、DeepSeek、豆包真实接口；`COST_BOUNDARY_UNKNOWN`、`NOT_PROVEN` 保持有效。
2. **WorkBuddy 默认未绑定模型**：公开 catalog 没有 WorkBuddy 服务条目，因此默认快照只显示未绑定 Runtime；测试宿主用 `client-default` 合成绑定证明机制可走通，真实 model_id 需宿主授权后填写。
3. **DeepSeek 仅声明**：`domestic_runtimes.json` 已提供统一接入点，但 adapter 默认禁用、额度与计费未知，当前不可派发。
4. **豆包仍是可发现不可自动执行**：历史证据不作为当前执行证明；catalog 的 `executable=NO`。
5. **LOCAL 未新增执行器**：本轮只完成分类与拒绝语义，避免与 E03 独立 TEST_ONLY 宿主、E04 权威授权快照/计量重复实现。
6. **未 push**：按要求只做本地提交。