# R17-B08 — Doubao Worker Integration Readiness

- 日期：2026-12-15（GMT+8）
- 性质：**离线接入准备**。未发起任何真实模型调用、未运行豆包 CLI、未修改真实授权/数据根/安全策略、未 push。
- 基线：AgentHub `r17/b08-doubao-readiness` @ `226f41b4e4b5ac5fb41e597aff28f4ac67d4b35b`（从 `r17/b07-audit` 同点新建的独立 worktree：`D:/AgentHub/dev/r17-b08-doubao-readiness`）
- 依据：前序 `reports/R16_A12_DOUBAO_AUTODISPATCH.md`（静态调查）、`deliverables/AH-DOUBAO-CONNECT-01`（CLI 能力/SIGTERM 事件）、现有 `DoubaoWorkerAdapter` 与 `engine/adapters/doubao_cli.py`。
- 状态口径：`PASS / FAIL / BLOCKED / UNKNOWN / NOT_RUN` 逐项标注；**未实测项一律不写成已通过**。

## 0. 结论（先读）

| 项 | 结论 |
|---|---|
| 本轮是否修复了"L01 Registry 旧豆包适配器路径错误" | **PASS（离线）**：`l01/registry.py` 由指向幽灵模块 `k03a_doubao` 的 `K03WorkerAdapter` 改指真实 `DoubaoWorkerAdapter`；实测 `create_adapter("doubao")` 可构造、`build_argv()` 不再抛 `ModuleNotFoundError` |
| 豆包现在是否可自动派发真实模型任务 | **BLOCKED / NOT_PROVEN**：公开默认 `enabled=false`，`capabilities.execution_verified=False`，Host Trust 未含 doubao，OS isolation 未强制，无随包真实执行证据；本轮不修改这些 |
| 公开默认配置 | 维持 `disabled / NOT_PROVEN`（`engine/configs/doubao_cli.json` enabled=false；L01 verified=false、production_eligible=false） |
| 本轮是否绕过 SIGTERM 安全策略 | **否**。未启动 CLI、未重试 canary、未关闭证书/吊销校验、未改安全策略 |
| 合成端到端测试 | **PASS 20/20**（`tests/test_r17_b08_doubao_readiness.py`），全部手写合成夹具，明确非真实抓包 |

## 1. 六个检查面逐项结果

### 检查面 1 — L01 Registry 中旧豆包适配器路径错误
- **事实**：`l01/registry.py:54-58`（修前）`adapter_id=k03a-doubao-adapter`、`adapter_module=l01.adapters`、`adapter_class=K03WorkerAdapter`；`l01/adapters.py:26` `MODULES["doubao"]=("k03a_doubao.adapter", ...)`；`k03a_doubao` 模块不在发行树中（`Glob`/`Grep` 仅命中该声明自身）。
- **复现（修前，只读函数调用）**：`registry.canonical("doubao-cli")="doubao"`、`available()=True`、`create_adapter()` 返回 `K03WorkerAdapter`，但 `build_argv()` 抛 `ModuleNotFoundError: No module named 'k03a_doubao'`。这是"看起来支持、实际必然失败"的直接原因。
- **本轮修复**：`SPECS["doubao"]` → `adapter_module=agenthub_workers.adapters.doubao`、`adapter_class=DoubaoWorkerAdapter`、`adapter_id=doubao-cli-adapter`、`transport=stdio-json`。
  - **刻意保持 `client_id="doubao"`**：`l01/bridge.py:401/687` 用 `spec.client_id` 覆盖 task 的 client_id，`AuthorityGate(client=spec.client_id)`、`config/quota_policy.json`、`config/worker_policy.json`、`agenthub_ext/registry.py` 均按 `doubao` 键匹配；改为 `doubao-cli` 会断授权链。真实适配器的 `client_id="doubao-cli"` 是其自身属性，与 L01 路由键是两层概念，不混用。
- **同步元数据**：`l01/capabilities.py` doubao 段 `adapter_id` 标签 `k03a-doubao-adapter` → `doubao-cli-adapter`（与 `matrix.py` / registry 一致）。**未改** `execution_verified`、`production_eligible`、`real_model_requests`、`blockers`。
- **验证**：见 §2 测试 T1–T6。

### 检查面 2 — CLI 参数契约与任务输出解析
- **输入 argv（两套路径，均有据）**：
  - worker 路径 `agenthub_workers/commands.py:42-56 build_doubao_argv`：`[exe] + argv_prefix + [-C cwd] + [--resume sid?] + [-p prompt] + [--model model?] + [--effort default low] + [--permission-mode default ask_always] + [--output-format json]`。
  - engine 路径 `engine/adapters/doubao_cli.py:689-721 build_argv`：无 `argv_prefix`、无 `--resume`（resume 走 env `AH_DISPATCHER_RESUME_SESSION_ID`，`:826-828`），`--model/--effort/--permission-mode` 无条件发出，permission 默认 `ask_risky`（`:52`）。
  - **漂移（本轮不改，列待验收）**：permission 默认 `ask_always` vs `ask_risky`；配置键 `model` vs `model_id`（见下）；`--resume` 实现不同。
- **模型键名断链（本轮不改，列待验收）**：worker 路径读 `config["model"]`（`commands.py:49-50`），但豆包配置只有 `model_id`（`engine/configs/doubao_cli.json:6`；`config/worker_policy.json`、`config/external_workers/projects.json` 无模型键）→ worker 路径 argv **当前不带 `--model`**，且 `adapters/doubao.py:37` 的 `expected_model=self.config.get("model")` 为 `None`。`parse_doubao_stdout` 本就不强制校验 `expected_model`（`parsers.py:198` 仅回填）。该项改变 argv 契约，在真实 `-p` 抓包缺失时**不作为"已修复"**，由测试 T14 固化当前诚实行为。
- **输出解析（严格，未放宽）**：`agenthub_workers/parsers.py:130-213 parse_doubao_stdout` 要求唯一 `type=result`、`subtype∈{success,None}`、`is_error is False`、顶层 `session_id|sessionId|conversationId`、`result` 文本非空、tool_calls 单 `Write` 且限定 `<cwd>/outputs/artifact.json` 等。
  - **实测**：把真实抓包形态的 `model list --json`（`{"type":"result","subtype":"success","is_error":false,"result":{"type":"model_list",...}}`）喂入 → `ok=False, reason_code=SESSION_MISSING`。**本轮未放宽任何校验**，并新增反例测试 T7/T8 固化。
  - 第二套 `engine/adapters/cli_output.py parse_cli_output` 较宽松（同一输入 → `verdict=CLI_SUCCESS_NO_TOOL_CALLS`），但 `doubao_cli.py:960-974` 将其映射为 `UNKNOWN/ARTIFACT_VALIDATION_PENDING` 或 `MODEL_TOOL_CALL_NOT_OBSERVED`，**不构成业务成功**。该宽松解析器本轮不改。
- 依据 CLI 2.38.2 help 的输入契约（前序 `K03_clients/probes/doubao_help.txt`），仓库内无 help 快照文本，离线无法复核开关拼写；help 本身不定义 JSON 输出结构。

### 检查面 3 — Agent Runtime 与 Model Service 的绑定
- 数据驱动绑定层 `agenthub_model_router/resource_binding.py` 以 `client_id=doubao` + `channel_id=doubao-cli` 精确 join，四级 `discoverable/selectable/executable/execution_verified`，缺证据即 `UNKNOWN/NO`，不做别名猜测；`tests/test_r17_resource_binding.py` 用合成夹具证明逻辑可表达 doubao，但随库真实输入（`config/model_resources.json`）只有 antigravity-cli(4) 与 codex(1)，**无 doubao 服务条目**。
- **硬白名单仍未放开（本轮不改，属"真实授权"边界）**：`model_routing.py:36-47/49-60/67-82`（tier/路由）、`agenthub_mcp.py:118/166/326/390/458-464`（enum + `_client_key_for`）、`provider_cli.py`（choices + 二元 client_key，多处）、`host_trust.py:150/378-385`（`allowed_providers` 默认仅 antigravity-cli/codex）、`agenthub_orchestration/runtime.py:150-153`（owner dispatch 明确排除非 codex/antigravity-cli）。
- **能力证据源均缺失**：`l01/capabilities.py:29-33` 指向的 K01/K02/K03 证据文件、`runtime_probe` 的 `<data_root>/evidence/runtime/doubao.json`、`acceptance_verify` 的 `doubao.json` 均不存在 → 当前权威态 `NOT_PROVEN`。
- 结论：doubao 在数据绑定层"可表达"，但在真实配置/白名单/证据层**不在可执行或已验证侧**。本轮未把这些状态改为 YES（改了即等于伪造授权）。

### 检查面 4 — 权限与预算配置
- 公开默认 `enabled=false`：`engine/configs/doubao_cli.json:2` 与 `artifact_worker.enabled=false`(:34)；gate 强制 `REAL_ADAPTER_DISABLED`(:323-326) + `AH_DISPATCHER_DOUBAO_REAL_ENABLE==1`(:327-331)。
- 预算：`agenthub_workers/matrix.py:54-84` `max_launches=1`、`timeout_seconds=75`、`retry=FORBIDDEN`、`real_client_status="NOT_RUN / NOT_VERIFIED"`、`blocker=REAL_PREFLIGHT_NOT_RUN`；`budget.py` 限 0–8、CONSUMED 不可重放；artifact gate 强制 `max_launches==1`(`doubao_cli.py:524-525`)，`max_timeout_seconds` cap 校验(:518-523)。
- Broker 校验链（`agenthub_host/broker.py`）：signed grant、doctor 哈希一致、canary qualification、`executable_pin ∈ security_policy.allowed_executable_sha256s`、OS isolation `production_eligible=True/REAL_OS_VERIFIED`。
- **配置面不一致（本轮不改，列待验收）**：`client_integration/configs/clients.json` 的 `doubao.real_status="VERIFIED_REAL_REQUEST"`、`permission_mode=ask_always`、`timeout=75`，与 config 默认 `enabled=false`、`matrix.NOT_VERIFIED`、`ask_risky` 冲突；且 `clients.json:4` 自述"historical run evidence is kept outside the distribution; no run directory ships"。运行期仍被 fail-closed 硬阻断，但"看似已启用"是风险，需真实证据到位后统一。

### 检查面 5 — 取消、超时、产物回收及未知用量
- 取消：`engine/supervision.py:290/325-327` 写 `cancel.request` 时间戳文件；`doubao_cli.py:1141-1161 cancel()` 也写该文件并回 `UNKNOWN/CANCEL_REQUESTED`。**不是立即进程树 kill**；实际终止由 supervisor 轮询发现（见下）。
- 超时：`engine/supervision.py:392-419 _watch()` 每轮先查 cancel → `CANCELLED`、再查 deadline → `TIMED_OUT`，命中即 `child.kill()+wait(5)`；并扫 stderr 匹配 PROVIDER_LIMIT/STREAM_ERROR。`timeout` 从 task/config 传入（`doubao_cli.py:808-819`），受 cap 限制(:518-523)。
- 产物回收：`agenthub_workers/adapters/_artifact_sync.py:29-55` 只复制 request 声明的 `expected_artifacts`，拒绝绝对路径/`..` 逃逸/符号链接/敏感名（auth/token/secret/.env/id_rsa）；`client_report.json` 自述"not a substitute for a client artifact"。**代码齐备但未真实跑过一次 `-p` 任务**。
- 未知用量：`doubao_cli.py:909` 硬编码 `usage_status="UNKNOWN"`、`provider_usage=None`；`cli_output.py:156-160` 仅从 CLI 最终 JSON 的 `usage` 键填值，`policy.py:45-53` 仅在 provider 给非负 token 时才 `REPORTED`。**未发现把 model list 或日志 usage 冒充计费的代码**。测试 T17 固化"合成夹具无 usage 时 parser 不虚构"。
- 状态诚实性：`watch/status/cancel/transcript`（`doubao_cli.py:1104-1177`）全部返回 `UNKNOWN` + `READBACK_PENDING/CANCEL_REQUESTED/TRANSCRIPT_PENDING`，明确"process outcome is not a submission verdict"。

### 检查面 6 — CLI/ACP 的真实能力边界
- **CLI-only ≠ MCP Worker**：`engine/configs/doubao_cli.json:12-13` `mcp_config_entry="NONE"` + 注释"Official 2.38.2 CLI has no CLI/project-level MCP config entry；mcpServers 是 ACP client request field only"；`doubao_cli.py:272-317 _mcp_capability_gate` 无 entry 且无 capability evidence → `NO_SUPPORTED_MCP_ENTRY`。官方 CLI 无 `mcp` 子命令（help + 包内静态检索 + 前序报告一致）。
- **ACP 未验证**：`discovery.py:423-435` 的 `cli.acp serve` 是根据 `--help` 动态探测，未实际 serve；前序 `AH-DOUBAO-CONNECT-01` 中 ACP 路径被安全策略拦截、`CLI_MCP_LOAD=NOT_VERIFIED`。当前可见的五个 Worker MCP 工具属**豆包桌面连接器（GUI 通道）**，不是 CLI 通道。测试 T20 固化 ACP 合成响应 `real=False`。
- **SHA pin 证据**：`client_integration/configs/clients.json:21` `executable_sha256=BD4CEBC2F79EF92D3844D21702D82E9267915FB30E220972B754540908C01AB4`（前序实测与本机 exe 一致，CLI 2.38.2）。本轮仅确认 pin 字段存在且为 64 位十六进制（测试 T18），**未在本轮重新核对磁盘二进制哈希**（属待验收）。
- **SIGTERM 安全策略**：前序 `AH-DOUBAO-CONNECT-01_REPORT.md:15/29/49` 记录 2026-11-26 两次 `-p` canary 被安全策略 SIGTERM、stdout/stderr 0 字节、判定 `BLOCKED_SECURITY_POLICY`，**未重试、未切模型、未绕过**。该报告与证据包在仓库外（`D:/AgentHub/deliverables/AH-DOUBAO-CONNECT-01/`），本轮未解包复核其哈希。本轮代码侧防绕过：`_launch` 四重 fail-closed（`doubao_cli.py:780-788` Leader authority + plan tuple、:793-796 prompt 解析、:733-746/:799-802 OS isolation gate、:830-852 `prompt_sha256` + receipt 校验）；`engine/supervision.py:329-340` 在 OS isolation 不可用时不 Popen，直接返回 `OS_ISOLATION_UNAVAILABLE`。空 stdout/stderr 不会判成功（`PARSE_FAILED→UNKNOWN`，`EXIT_NONZERO→BLOCKED`）。**本轮未触发、未绕过该策略。**

## 2. 合成端到端测试

文件：`tests/test_r17_b08_doubao_readiness.py`（20 用例，**全部离线、手写合成夹具、无真实抓包**）。

| 编号 | 用例方法 | 覆盖 | 结果 |
|---|---|---|---|
| T1 | `test_doubao_spec_points_to_real_adapter` | 检查面 1 | PASS |
| T2 | `test_no_ghost_k03a_module` | 检查面 1 | PASS |
| T3 | `test_create_adapter_and_build_argv_offline`（含 argv 顺序） | 检查面 1/2 关键回归 | PASS |
| T4 | `test_aliases_still_canonicalise` | 检查面 1（授权链不破坏） | PASS |
| T5 | `test_capabilities_label_aligned_without_promoting_verification` | 检查面 1/3 | PASS |
| T6 | `test_production_view_stays_not_proven` | 默认 NOT_PROVEN | PASS |
| T7 | `test_model_list_rejected_by_worker_parser` | **model list 不作执行证据** | PASS |
| T8 | `test_model_list_rejected_with_expected_session_too` | **model list 不作执行证据** | PASS |
| T9 | `test_synthetic_task_result_accepted_with_real_shaped_envelope` | 正例（合成） | PASS |
| T10 | `test_task_id_mismatch_still_rejected` | 不放宽校验 | PASS |
| T11 | `test_error_subtype_still_rejected` | 不放宽校验 | PASS |
| T12 | `test_adapter_parse_rejects_model_list` | adapter 层拒绝 | PASS |
| T13 | `test_adapter_capabilities_are_honest` | `real_client_status=NOT_VERIFIED` | PASS |
| T14 | `test_expected_model_is_not_invented_when_config_uses_model_id` | 模型键漂移（固化现状，非修复） | PASS |
| T15 | `test_engine_config_defaults_disabled` | 默认 disabled | PASS |
| T16 | `test_matrix_public_default_not_verified` | 矩阵默认 | PASS |
| T17 | `test_usage_is_unknown_not_fabricated` | 未知用量 | PASS |
| T18 | `test_sha_pin_present_in_adapter_table` | pin 字段存在（非磁盘核对） | PASS |
| T19 | `test_cli_has_no_mcp_config_entry` | CLI 无 MCP entry | PASS |
| T20 | `test_acp_is_not_promoted_to_verified` | ACP 边界 | PASS |

运行命令与结果：
```
cd D:/AgentHub/dev/r17-b08-doubao-readiness
python -B -X utf8 -m unittest tests.test_r17_b08_doubao_readiness
Ran 20 tests ... OK
```

## 3. 测试执行与回归

- **B08 新测试**：20/20 PASS。
- **相关回归**（`test_r17_b01_resources`、`test_r17_resource_binding`、`test_r17_orchestration_core`、`test_v142_registry`、`test_model_resources_and_pin_safety`、`test_v051_client_discovery`、`test_v051_provider_verification` 等 82 用例）：78 PASS，**4 FAIL/ERROR 全部集中在 `tests.test_r17_b01_runtime`**（`test_authority_claims_do_not_override_policy` ERROR、`test_concurrent_start_one_authorization_one_launch` / `test_full_synthetic_epoch_and_cross_layer_duplicate` / `test_lost_start_ack_keeps_reservation_uncertain` FAIL）。
- **对照实验**：在 worktree 中 `git stash` 临时还原本轮两处代码改动后重跑 `test_r17_b01_runtime`，得到**完全相同的 4 项失败**（13 用例中 3 FAIL 1 ERROR，`UNCERTAIN_REPLAY_FORBIDDEN != UNKNOWN_REQUIRES_RECONCILE` 等）。证明这 4 项是 **226f41b 基线固有失败，与 R17-B08 改动无关**。随后 `git stash pop` 已完整恢复改动，stash 已清空。
- 未跑全量 92 个 root 测试文件（时间/范围所限）；仅跑与本任务直接相关的模块 + B08 新测试。如需全量门禁，列待验收。

## 4. 待验收事项（本轮未做，不得视为已通过）

1. **真实 `-p --output-format json` 抓包**：确认任务执行 JSON 是否真有 `session_id`/`result.content`/`usage`/`tool_calls`，作为 golden fixture；据此才决定 `parse_doubao_stdout` 是否需调整（**当前不放宽**）。
2. **模型键名 `model` vs `model_id` 与 permission 默认漂移**：真实抓包后统一；否则 worker 路径 argv 不带 `--model`，模型绑定一致性无运行时证据。
3. **SIGTERM 安全策略**：仍未解除，历史 canary 为 `BLOCKED_SECURITY_POLICY`；任何真实 `-p`/`--resume`/`acp serve` 调用需在用户授权与安全策略允许下单独进行，失败不重试、不绕过。
4. **Host Trust / pin / 授权**：本机当前数据根未含 doubao，需在用户确认后重签信任并 pin exe SHA-256（`BD4CEBC…01AB4`），核对磁盘二进制与 pin 一致；`quota_policy.json` doubao 预算当前为 0。
5. **OS isolation**：`engine/supervision.py` 在无 OS 强制时不 Popen；真实派发需后端隔离处于 enforced 且 canary qualification 为 `REAL_OS_VERIFIED`。
6. **四处硬白名单 + owner runtime 名单**：是否将 doubao 加入"识别/路由"层（不放行执行），需单独决策；`host_trust.allowed_providers` 属真实授权，未确认前不动。
7. **随库真实执行证据**：`clients.json` 声称 2026-12-01 RESULT_READY 但证据包不在发行内；需取得可复核的 run 目录/产物哈希/launch fact 后再谈 `execution_verified`。
8. **CLI/ACP 能力**：`acp serve` 初始化、CLI 是否接受 `--model seed-lite-7b`、退出码/is_error/subtype 与真实成功映射，均需真实验证。
9. **全量回归门禁**：本轮只跑相关子集；`test_r17_b01_runtime` 的 4 项基线固有失败需由对应负责人处理，非 B08 范围。

## 5. 改动文件清单（本轮）

| 文件 | 改动 | 性质 |
|---|---|---|
| `l01/registry.py` | doubao ClientSpec 指向真实 `DoubaoWorkerAdapter`，adapter_id/transport 对齐；client_id 保持 `doubao`；verified 状态不变 | 离线路径修复 |
| `l01/capabilities.py` | doubao adapter_id 标签统一为 `doubao-cli-adapter`；未改任何验证/资格字段 | 元数据一致性 |
| `tests/test_r17_b08_doubao_readiness.py` | 新增 20 合成离线测试 | 新增测试 |
| `docs/R17_B08_DOUBAO_WORKER_READINESS.md` | 本报告 | 新增文档 |

未改：任何 `configs/*.json`、`clients.json`、`host_trust.json`、四处白名单、`parsers.py`、`commands.py`、engine 适配器、数据根、安全策略。未 push。
