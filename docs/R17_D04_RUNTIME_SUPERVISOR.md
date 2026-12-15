# R17 D04 · 宿主运行时监管接入

B06 证明了合成进程可以在独立进程里被监管，但放行点是本地夹具、启动证据是夹具自述。D04 把监管器接到已有的 Host Broker 生命周期上：仍然只有一套监管器（`execution_supervisor`），一套业务账本（`plan_store`），一套宿主事实账本（`agenthub_host.state.ReplayJournal`）。新增的只是它们之间的一层端口边界。

## 1. 端口边界

`engine/launch_port.py` 定义 `LaunchPort`：`prepare → start → poll / cancel → reconcile → close`，外加只读的 `host_state`。账本持有授权（租约代次、attempt、启动预留），端口只负责把这份授权换成操作系统事实，不保存任何业务状态。

| 实现 | 用途 | 证据等级 | 进程身份来源 | 启动闸门 |
|---|---|---|---|---|
| `FixturePort` | B06 原有合成工作 | `LOCAL_TEST_JOB` | `Popen` + Job + FILETIME | stdin 单字节 |
| `BrokerPort` | 真实 Host Broker | `HOST_BROKER_ISOLATED`（生产）/ `LOCAL_PROCESS_ONLY`（本地验收） | Broker 自己的挂起测量 | `ResumeThread` + 签名 permit |

端口契约要求 `start` 是"短、本地"的操作。监管器会在账本写锁内调用它（与 B06 的门闩语义一致）。任何需要远端 RPC 的端口都不能这样接，必须另行设计，这一点写在模块文档里，不能悄悄扩宽。

`BrokerPort` 在 `prepare` 前用 `_assert_request_scope` 核对待启动请求的 `plan_id / step_id / run_id / attempt_id`；`start/poll/cancel` 前用 `_owned` 核对该句柄是否由本实例、本代次创建。旧执行者拿到别人的句柄只会得到 `STALE_EXECUTOR_REFUSED`。

## 2. 一次启动的账本顺序

`engine/execution_supervisor.py` 的 `execute` 现在是：

1. `try_start_step` + `set_plan_status(RUNNING)`：认领 attempt。
2. `reserve_launch` → `record_launch_intent`：预留预算、写下"允许越过库-进程边界"的意图。
3. `port.prepare`：创建**未启动**进程（夹具门闩 / Broker 挂起进程 + 签名 resume-permit）。
4. 锁内校验执行代次后写 `LAUNCH_PREPARED`：持久化 `launch_id`、`pid`、`creation_ticks`、端口、证据等级。崩溃在这里留下的是一条可对账记录，而不是猜测。
5. `consume`：锁内复核代次 + 取消意图，写唯一 `B06_GATE_CONSUMED`。
6. 锁内再复核一次代次与取消，然后 `port.start`。
7. `confirm_launch`：`pid` 取自**端口测量**的身份，`proof` 记录 `launch_id`、`fact_sha256`、`verified`、`tier`、`request_sha256`。
8. 轮询循环：每四分之一租约续期；读取消意图；`port.poll`。
9. `finish`：终态事件 + 步骤/计划状态在同一事务提交。

失败分支：

- 放行前取消 → `port.close` 释放挂起进程 → `release_launch(start_prevented=True)` → `CANCELLED`，预算不扣。
- `prepare` 被拒且能证明未创建进程（`SecurityError` / 夹具构造失败）→ 释放预留 → `FAILED`。不能证明的一律走租约过期 + 隔离。
- 启动发生但启动事实验不过 → 杀掉进程树 → `LAUNCH_START_REFUSED` → 步骤 `UNCERTAIN`、计划 `FAILED`、终态 `UNKNOWN`，**预留保留**（`unresolved=True`），等待人工结算。
- 运行中 `port.poll` 返回 `UNKNOWN` → 不宣称任何终态，步骤 `UNCERTAIN`。

## 3. 与 Broker 状态对齐

| Broker / 端口 | 计划终态 | 说明 |
|---|---|---|
| `SUCCEEDED` | `COMPLETED` | 退出码 0，`tree_empty` 来自 Job |
| `FAILED` | `FAILED` | 保留真实退出码 |
| `CANCELLED` | `CANCELLED` | 仅当 Job 已空 |
| `TIMEOUT` | `TIMEOUT` | 由宿主判定并写 outcome fact |
| `UNKNOWN` / `NOT_STARTED` / `PREPARED` | `UNKNOWN` | 保持预留或扣数，不重放 |
| 启动事实未验签 | `UNKNOWN` + `LAUNCH_START_REFUSED` | 预留保留 |

超时只有一个权威。`BrokerPort.enforces_timeout = True` 时，超时由 Broker 在 `poll` 里判定并写入宿主账本；监管器只留"超时 + 3 秒"的看门狗，触发时按 `HOST_TIMEOUT_NOT_CONFIRMED` 记 `UNKNOWN`，不会凭空写 `TIMEOUT`。夹具端口相反：`enforces_timeout = False`，监管器自己判定。子秒超时在 Broker 协议里无法表达（`timeout_seconds ≥ 1`），请求侧向上取整到 1 秒，账本仍记录用户请求值。

## 4. 启动事实的校验

`BrokerPort._verify_fact` 用调用方钉住的 `TrustCatalogue` 调 `verify_envelope`（真实 CNG 验签），然后强制绑定：

- `launch_id`、`service_instance`、`request_sha256` 必须与本次预留一致；
- 启动事实里的 `observation.pid` 和 `creation_ticks` 必须与 `prepare` 时测到的身份一致（防"签名是真的，但描述的是另一个进程"）。

验不过就是 `verified=False`，`confirm_launch` 不会发生。`catalogue=None` 时返回 `verified=None`，同样不构成确认。

`status()` 会带上只读的 `host` 视图（宿主账本里的 `state`、已记录的事实名、事实摘要）。`evidence()` 只**提议** `proposed_started`，从不自行结算：有确认事实就 `True`，宿主明确 `NOT_STARTED` 才 `False`，其余为 `null`，交给人。

## 5. 复跑

~~~powershell
$python = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
$root = Join-Path $env:TEMP ([guid]::NewGuid())
$env:AGENTHUB_DATA_ROOT_MODE = 'test'
$env:AGENTHUB_TEST_DATA_ROOT = $root
Remove-Item Env:AGENTHUB_DATA_DIR -ErrorAction SilentlyContinue
$profile = Join-Path $root 'port.json'
'{"schema":"agenthub.supervisor-port-profile/1","mode":"local-test"}' | Set-Content $profile

# 夹具端口（B06 语义）
& $python -I -B engine/execution_supervisor.py submit demo --delay-ms 800
& $python -I -B engine/execution_supervisor.py once

# Host Broker 端口（本地进程隔离 + 真实签名/账本）
& $python -I -B engine/execution_supervisor.py submit real --delay-ms 1500
& $python -I -B engine/execution_supervisor.py serve --port broker --port-profile $profile
& $python -I -B engine/execution_supervisor.py status real --port broker --port-profile $profile
& $python -I -B engine/execution_supervisor.py evidence real --port broker --port-profile $profile

& $python -B -m unittest tests.test_d04_runtime_supervisor -v
~~~

`evidence` 只输出建议，不写库。人工结算仍走 `plan_store.reconcile_launch_budget`（`plan reconcile-budget`），必须带操作者、原因和证据串。

## 6. 本地验收证据（2026-12-15）

Windows，CPython 3.12.10，SQLite 3.49.1。独立临时根、真实本地进程、真实 P-256 签名（OpenSSL 后端）与真实 CNG 验签、真实 replay journal。未跑真实模型请求，未安装服务，未改正式安装。

| 组 | 通过 | 覆盖 |
|---|---:|---|
| `test_d04_runtime_supervisor.py` | 13 | 验签启动/结果事实、验签失败不确认、宿主判定超时、Leader 退出后独立运行、双监管者争抢、取消杀进程树、监管器强杀+重启、崩溃窗口人工结算、隔离计划拒绝新执行者、外来句柄与跨代请求、生产接线 fail-closed、本地档案需测试根、夹具仍是默认 |
| `test_b06_supervisor.py` | 11 | B06 语义回归（夹具端口） |
| `test_c01_recovery_quarantine.py` | 9 | 隔离闸门 |
| `test_b03_quota.py` + `test_b03_recovery.py` | 3 + 5 | 额度事务与恢复 |
| `test_b06_mcp.py` | 2 | MCP 面回归 |
| `test_production_broker*.py` | 19 | Broker 生命周期与故障注入 |
| `test_production_state_reliability.py` | 12 | replay journal |

另外两份可复跑的现场证据：

- `python -B docs/audit/r17_d04/repro_live.py`：走 CLI 的四段真实链路（提交→独立监管器→验签确认→取消杀树→强杀重启→UNCERTAIN 与人工结算建议），11/11 检查通过，输出见 `docs/audit/r17_d04/live_transcript.txt`。
- `docs/audit/r17_d04/blockers.json`：`production` 档案的实际阻断清单（BLOCKED + 14 条）与本地档案的自我描述。

`test_final_packaging.py` 中 `test_snapshot_copies_only_verified_vendor_files` 一条在本 worktree 干净基线上同样报 `NOT_RUN`（worktree 里 `tools/browser/node_modules` 是 gitignore 内容，不存在），与本次改动无关，未计入上表。

## 7. 未证明的事

- **不是 OS 沙箱。** `LOCAL_JOB_ONLY` 档案的观测明确写着 `appcontainer=False`、`dedicated_principal=False`、`filesystem_boundary=NOT_VERIFIED`、`network_boundary=NOT_VERIFIED`。本地档案下 Broker 的 `doctor()` 为了走通它自己的门禁返回了 `READY`，但端口与账本上的等级是 `LOCAL_PROCESS_ONLY`，`supports_real_mode` 为 `False`。
- **不是真实模型验收。** 子进程是固定脚本，`model_requests=0`，没有 provider 结算。
- **不是整机重启验收。** 只做了监管器进程强杀 + 重启，没有重启 Windows。
- **没有独立系统身份。** 本地子进程沿用当前用户令牌。

## 8. 剩余生产阻断

`engine/host_broker_wiring.py` 的 `production` 分支不会降级到本地档案，缺任何一项都返回 blocker 并让 CLI 以 3 退出：

| blocker | 含义 |
|---|---|
| `DEPLOYMENT_NOT_PINNED` / `SECURITY_POLICY_NOT_PINNED` / `VERIFICATION_SCOPE_NOT_PINNED` | 没有钉死的公开身份、安全策略与验证范围 |
| `HOST_KEY_NAME_NOT_PINNED` / `HOST_KEY_NOT_PROVISIONED` | 没有 CNG Host 身份 |
| `AUTHORITY_CATALOGUE_NOT_PINNED` / `HOST_CATALOGUE_NOT_PINNED` | 没有钉死的信任目录 |
| `REPLAY_JOURNAL_NOT_PRODUCTION_ANCHORED` | 宿主账本没有生产锚点 |
| `AUTHORITY_GRANT_CHANNEL_NOT_DEPLOYED` | 没有 Authority 授权通道（在线 Worker 授权边界未解决） |
| `EXECUTOR_TOKEN_PROVIDER_NOT_DEPLOYED` | 没有专用执行者令牌来源 |
| `DISPATCH_CHANNEL_NOT_DEPLOYED` | 没有认证派发通道 |
| `CANARY_QUALIFICATION_NOT_EXECUTED` | 没有文件/网络 canary 资格证明 |
| `SERVICE_IDENTITY_NOT_INSTALLED` | 没有独立服务身份 |

`blockers.json` 里那条清单是"一个只声明 `host_key_name` 的最小生产档案"的结果，所以还会出现 `DEPLOYMENT_NOT_PINNED`、`SECURITY_POLICY_NOT_PINNED`、`VERIFICATION_SCOPE_NOT_PINNED`、`AUTHORITY_CATALOGUE_NOT_PINNED`、`HOST_CATALOGUE_NOT_PINNED`、`CANARY_PROOF_NOT_PINNED`、`EXECUTABLE_PINS_NOT_PINNED`、`JOURNAL_NOT_PINNED`（钉死件一律按档案键名派生 `<KEY>_NOT_PINNED`／`<KEY>_MISSING`）。候选档案若给了 journal 但没有生产锚点，换报 `REPLAY_JOURNAL_NOT_PRODUCTION_ANCHORED`。无论哪种组合，结论都是 BLOCKED。

`LOCAL_PROFILE_REQUIRES_ISOLATED_TEST_ROOT` 之外的任何"降级运行"都不存在：测试根缺失时监管器不启动扫描。

## 9. 与其它 R17 任务的分工

- **D01（总体集成）**：本分支不需要改 Router/L01/MCP。接入点只有三处：`engine/execution_supervisor.py` 的 `sweep(port=...)`、`engine/host_broker_wiring.py` 的档案解析、`scripts/build_release.py` 的三条清单。生产接线要等 Authority 通道和专用令牌落地后才可打开 `production` 分支。
- **D02（L01 预算事务）**：`finish(unresolved=True)` 是唯一新增的账本写法，只在"可能已启动但证据不足"时使用，且必须 `launches_reserved == 1`，不会把未结算预留清零。预算换算仍只走 `plan_store`。
- **D03（WB 特有协议）**：本分支不碰 WorkBuddy 协议与在线 Worker 边界。
- **C01**：隔离闸门原样生效；D04 只验证"隔离后的计划，新代次和新进程都领不到工作"。

## 10. 已知缺口

- `prepare`（授权 + 建进程）与单次 `start`（验签 + resume）都在租约内完成，但没有独立心跳。二者都是有界的本地操作；如果未来换成远端授权，需要先引入独立心跳线程再接入。
- 宿主账本的全量 `ReplayJournal.recover` 未由监管器调用：它会把他活实例的 launch 标成 `UNKNOWN`，在多监管者共存时会误伤。监管器只按 `launch_id` 只读查询。
- 取消/超时后若 `cleanup` 失败，句柄不重试，终态已是既成事实，只保留证据。