# R17-E04 — Authority Snapshot 与诚实用量计量

状态：本地实现与回归验证完成（分支 `r17/e04-authority-usage`，基线 `c2edd6de`）。
范围：A12 `b01.authority_snapshot` 待验契约、MCP/Runtime 授权门控、执行证据 v2、用量语义。
非目标：新增授权系统、真实费用豁免、真实模型请求、修改 D02 结算账本。

## 1. 信任链

```
Host Trust（manifest + Ed25519 authority key）
        │
        ├── signed trust root（trust_roots.json，日预算）
        └── signed owner lease（owner_leases.json，租约到期）
                    │
                    ▼
        build_authority_snapshot()          ← 只读取上述权威事实
                    │  approval_epoch = ahae1.<payload>.<digest>
                    ▼
        Invocation / HostAttempt             ← epoch 只是绑定令牌
                    │
                    ▼
        verify_authority_snapshot()          ← 执行前重新解析实时 grant / 配额 / 主机身份
                    │
                    ▼
        WorkerExecutor.execute()             ← 通过后才允许 binding、request、launch
                    │
                    ▼
        issue_execution_attestation()       ← 执行后签发 v2 证据（绑定产物/模型/通道/epoch）
```

关键点：`approval_epoch` **不是能力**。两个相同字符串不构成授权；执行时重新解析签名
trust root / owner lease，检查项目、provider、模型、通道、attempt、主机身份、租约到期、
日预算与实时配额。快照本身不新增授权库，只投影既有 `host_trust`、`trust_policy`、
`owner_lease`、`provider_verification` 与 `personal.quota` 的事实。

## 2. Authority Snapshot（`agenthub.authority-snapshot/1`）

由 `agenthub_orchestration.authority.build_authority_snapshot()` 在服务端构造，调用方
不能提交布尔值代替。主要字段：

| 字段 | 含义 | 权威来源 |
| --- | --- | --- |
| `project_root` | 规范化项目绝对路径 | 调用方绑定，执行时比对 |
| `provider` / `model_id` / `service_id` | 通道、模型、服务绑定 | 统一授权 gate + binding |
| `operation_kind` / `attempt_id` | 操作类型与单次 attempt | 宿主任务 |
| `permission_state` | `VERIFIED` / `DENIED` / `UNKNOWN` | 实时 grant 解析 |
| `identity_state` | 主机身份是否可信 | `host_trust.verify_host_trust` |
| `quota_state` | 配额是否可证明 | 日预算 / launch bucket |
| `auth_source` | `trust_root` / `owner_lease` / `test_only` / `none` | 实际通过的 grant |
| `grant` | grant id、创建/到期、允许 provider/模型、日预算 | 签名 trust root 或租约 |
| `host` | host instance、authority key id、backend | Host Trust |
| `launch_budget` / `daily_budget` | 本地 launch 与日执行预算快照 | `provider_verification.budget` / `inspect_daily_budget` |
| `blocker` | 失败码与细节（失败时） | 首个拒绝事实 |
| `approval_epoch` | 绑定令牌（仅 VERIFIED 时非空） | `mint_approval_epoch` |
| `digest` | 规范化 JSON 的 SHA-256 | 完整性校验 |

构造规则：

- `execution_tier=TEST_ONLY`：信任统一 gate 的布尔结果，`trusted=false`，不签发 epoch。
  生产 MCP 的 `host_test_only()` 恒为 `False`，不会走此分支。
- 非 test：先验证 Host Trust；再按 `decision.auth_source` 的顺序重新解析 **signed**
  trust root（含日预算、模型 allowlist、敏感路径检查）或 **signed owner lease**
  （含租约有效期、provider）。
- owner lease 还要求统一 gate 的 `policy_ok` / `worker_ok` / `prereq_ok` 不为 `False`。
- 配额未知时 `quota_state=UNKNOWN`，不生成 epoch；launch bucket 未知绝不假设为 1。
- 任何失败返回 `DENIED`/`UNKNOWN + blocker`，不抛异常给 MCP 调用方。

### Epoch 结构与验证

`ahae1.<base64url(canonical JSON)>.<sha256 前 32 hex>`。payload 绑定：

`source, grant_id, grant_created, grant_expires, project, provider, model, service,
operation, attempt, host_instance_id, authority_key_id, issued_at, digest`

`verify_authority_snapshot()` 的检查顺序：

1. schema、digest、全部绑定字段与 epoch payload 一致；
2. Host Trust 仍有效，`host_instance_id` / `authority_key_id` 未变化；
3. 实时 grant 仍存在且 id 一致（trust root 重新匹配；owner lease 重新验签且未撤销/过期）；
4. 实时配额仍为 `VERIFIED`（日预算剩余 > 0；owner lease 的 launch bucket 为正）；
5. 快照年龄 ≤ 15 分钟；grant 到期时间未过。

任一失败映射为 `AUTHORITY_SNAPSHOT_INVALID` / `MISMATCH` / `STALE` /
`APPROVAL_EPOCH_REQUIRED`。Runtime 在 binding 解析与进程启动之前执行该验证。

### 重放与并发

- epoch 只对单一 `attempt_id` 有效；同一 attempt 的第二次 dispatch 会命中
  attempt 历史（`NO_SAFE_REPLAY` 或 `UNCERTAIN_REPLAY_FORBIDDEN`）。
- `WorkerExecutor.execute()` 用文件锁串行化 lookup + 日准入；快照构造本身无状态，
  并发构造产生不同 epoch，每个都能独立验证。
- 仅比较“任务 epoch == 宿主 epoch”不再是通过条件；两侧都非空相等后仍必须过快照验证。

## 3. 诚实用量计量（`agenthub.usage-accounting/1`）

`agenthub_orchestration.usage.build_usage_accounting()` 统一输出九个计数器，每个都有
`state`（`MEASURED` / `REPORTED` / `UNKNOWN`）、`value`、`evidence`、`source`。

| 计数器 | 证据 | 规则 |
| --- | --- | --- |
| `process_launches` | `launch_started=true` 或 `start_outcome=STARTED` | 一次进程启动记 1；`STARTED_UNVERIFIED` / 缺失 → UNKNOWN |
| `local_http_requests` | 宿主 HTTP 观测 | 本地 CLI 适配器记 MEASURED 0（宿主自身未发 HTTP）；其他缺失 → UNKNOWN |
| `provider_requests` | `actual_model_requests` / `provider_request_count` / provider receipt id | 只有 provider 侧观测才计数；进程启动不等于请求 |
| `input/output/total_tokens` | worker `usage` | REPORTED；缺失 → UNKNOWN |
| `credits` | worker `usage.credits` | REPORTED；缺失 → UNKNOWN |
| `cost_usd` | `provider_billing` / `usage` 中的金额 | 只有 provider 账单才 REPORTED；零 token 不推出零费用 |
| `daily_executions` | `trust_policy.inspect_daily_budget` | 日账本 used/limit，MEASURED |

规则：

- `UNKNOWN` 永远保持 `None`，不写成 0 或 1；`provider_request_count()` 返回 `int | None`。
- `launch_started=True` 只证明一次进程启动；`model_requests` 不再由它推导。
- 零 token 不证明零费用；`billing_disposition` 只是处置，不是价格。
- D02 的 `agenthub.l01.settlement/1` 原样透传并标 `authoritative`，本模块不重算退款。
- `TEST_ONLY` 合成适配器把 provider/local HTTP 记为 **MEASURED 0**（无真实传输），
  token/cost 仍按 receipt 或 UNKNOWN。

MCP 与 workflow 的展示字段 `model_requests`、`process_launches`、`workflow_model_requests`
均来自上述计数器；未知时为 `null`，不再回落为 0/1。

## 4. 执行证据 v2（`agenthub.execution-evidence/2`）

`issue_execution_attestation()` 总是签发 v2，body 绑定：

`identity(task/plan/step/run/attempt/client), project_root, execution_tier,
approval_epoch, result_status, artifacts_digest, model_id, service_id, issued_at`

- 签名域与 v1 分离（`AH-R17-EXECUTION-EVIDENCE-v2`），签名覆盖全部 body 字段。
- v1 仍可验证，但不能用于声称模型/通道绑定（否则 `EVIDENCE_SCHEME_INVALID`）。
- `verify_execution_attestation()` 校验身份、项目、tier、epoch、结果状态、产物摘要、
  模型、通道、签发时间（24 小时）与 authority key id。
- `make_result_contract()` 只有收到验签通过的 attestation 才允许
  `REAL_VERIFIED`；调用方自填 `execution_verified=true` 会被
  `UNVERIFIED_CLAIM_FORBIDDEN` 拒绝。模型/通道不一致分别报
  `EVIDENCE_MODEL_MISMATCH` / `EVIDENCE_CHANNEL_MISMATCH`。
- Runtime 仅在 `launch_started=true` 且非 test 时签发；签发失败不伪造，
  `attestation_status=UNAVAILABLE`。

## 5. 对抗与回归实验

新增 `tests/test_r17_e04_authority_usage.py`（30 项），覆盖：

| 场景 | 断言 |
| --- | --- |
| 伪造 `authorized=True`、无 Host Trust | `DENIED`、无 epoch、blocker 非空 |
| trust root 快照 | epoch 以 `ahae1.` 开头、绑定 grant/主机/attempt |
| digest 篡改 | `AUTHORITY_SNAPSHOT_INVALID` |
| 跨项目 / 跨模型 / 跨通道 / 跨 attempt 复用 | `AUTHORITY_SNAPSHOT_MISMATCH` |
| 随机 `mcp-epoch-*` / 缺失 epoch | `AUTHORITY_SNAPSHOT_INVALID` / `APPROVAL_EPOCH_REQUIRED` |
| 快照过期（>15 分钟） | `AUTHORITY_SNAPSHOT_STALE` |
| 日预算耗尽、执行前配额被花掉 | 快照 DENIED / 验证 STALE |
| 撤销 trust root / 撤销 lease | 验证 STALE |
| owner lease 配额未知 | `UNKNOWN`，不假设 1 |
| 并发构造 8 个快照 | epoch 唯一且逐个可验 |
| 缺失 receipt、启动未证实 | 计数器 UNKNOWN |
| launch=true 但无 provider 观测 | `process_launches=1`，`provider_requests=UNKNOWN` |
| 零 token | token REPORTED 0，cost UNKNOWN |
| provider 账单 / D02 settlement | cost REPORTED；settlement 原样透传且 authoritative |
| 证据模型/通道不符、跨项目、过期、篡改 | 对应 `EVIDENCE_*` 错误 |
| Runtime 缺快照 / 过期 / 跨项目 | `AUTHORITY_SNAPSHOT_REQUIRED` / `STALE` / `MISMATCH` |
| MCP Invocation | 不再生成 `mcp-epoch-*`；每个 attempt epoch 不同 |

A12 契约 `b01.authority_snapshot` 已从 PENDING 改为 AVAILABLE，并新增
`b01.usage_accounting`；`A12-005C` 验证“伪造快照不产生 epoch”与“用量未知不推断”。

运行（CPython 3.12.10，全部模型请求 Mock）：

```powershell
# 在 worktree 根目录执行，使用 CPython 3.12.10
$root=(Resolve-Path .).Path
$tmp=Join-Path $env:TEMP ('ah_e04_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
$env:AGENTHUB_DATA_ROOT_MODE='test'
$env:AGENTHUB_TEST_DATA_ROOT=$tmp
$env:AGENTHUB_DATA_DIR=''
$env:PYTHONPATH="$root;$root\src"
python -B -X utf8 -m unittest tests.test_r17_e04_authority_usage tests.test_a12_cross_layer_acceptance
```

已知环境限制：`test_v053_mcp_ergonomics.test_mit_license_and_release_guard_unblocked`
在缺少 `tools/browser/node_modules` 的 worktree 中报 `VENDOR_MISSING`，与本次改动无关。

## 6. 剩余信任边界

- 快照 digest 是无密钥摘要，只保证结构完整性；真正授权来自执行时的实时 grant /
  主机身份 / 配额复核。调用方即使重算 digest，也无法伪造签名 grant 或主机 key。
- trust root 的日预算由 `trust_policy` 账本与 `daily_admission` 双重执行；快照验证
  只读检查，不代替扣减。零预算时 MCP prepare 会拒绝，执行前预算被花掉则验证 STALE，
  dispatch 仍会再次 fail-closed。
- `provider_requests` 依赖适配器/供应商侧观测；没有观测就是 UNKNOWN，不会用进程
  启动或 HTTP 发送补齐。`cost_usd` / `credits` 是 REPORTED，不是独立计量。
- `STARTED_UNVERIFIED` 只表示 broker 声称启动，不能证明进程存在，故计 UNKNOWN。
- 证据签名依赖 Host Trust authority key；key 不可用时结果保持 `UNAVAILABLE`，
  不会降级为自签或调用方证据。
- 本实现不改变 D02 的结算/退款语义；settlement 只透传，避免第二套预算账本。