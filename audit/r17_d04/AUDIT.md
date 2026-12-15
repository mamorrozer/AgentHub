# R17-D04 审计记录

分支 `r17/d04-runtime-supervisor`，worktree `D:\AgentHub\dev\r17-d04-runtime-supervisor`。

基线 `723eb9e`（`r17/b05-integration`），第一步先并入 C01（`5bb5217`）作为隔离闸门基线。
环境：Windows，CPython 3.12.10，SQLite 3.49.1，`cryptography 51.0.1`（OpenSSL 后端真签名）+ 系统 CNG 真验签。

## 1. 本分支做了什么

新增/修改的解释见 `docs/R17_D04_RUNTIME_SUPERVISOR.md`。要点：

- 只新增一个端口抽象 `engine/launch_port.py`，让监管器不再直接持有 `FixtureJob`；`FixturePort` 保持 B06 语义，`BrokerPort` 走既有 Host Broker。
- 监管器的账本、事件、代次、心跳、取消意图全部留在 `plan_store` + `execution_supervisor`，没有第二套账本；进程身份、隔离与结果事实的权威仍在 `agenthub_host`，没有第二个监管器。
- `engine/host_broker_wiring.py` 是唯一接线入口，`production` 分支 fail-closed，永不降级到本地档案。

## 2. 证据

| 证据 | 位置 | 结果 |
|---|---|---|
| D04 测试 | `tests/test_d04_runtime_supervisor.py` | 13/13 |
| 现场链路（CLI，真实进程） | `audit/r17_d04/repro_live.py` → `live_transcript.txt` | 11/11 |
| 故障注入子进程 | `tests/d04_supervisor_probe.py` | 被 D04 测试作为子进程调用 |
| 生产阻断 | `audit/r17_d04/blockers.json` | BLOCKED，14 条 |
| 既有回归 | `test_b06_supervisor` 11、`test_c01_recovery_quarantine` 9、`test_b03_quota` 3、`test_b03_recovery` 5、`test_b06_mcp` 2、`test_production_broker` 8、`test_production_broker_reliability` 11、`test_production_state_reliability` 12 | 全绿 |

D04 的 13 项另外经项目自有 harness 复核（`ah_run_local_check`，项目 venv 的 CPython 3.12.10）：PASSED，`model_requests: 0`。此前该 harness 下 8 项报 `LOCAL_PROFILE_REQUIRES_ISOLATED_TEST_ROOT`，原因是测试依赖调用者预设的环境变量；已改为测试内显式给出环境，不再依赖启动者。这一条同时说明闸门本身是生效的。

`test_final_packaging.test_snapshot_copies_only_verified_vendor_files` 报 `NOT_RUN`：worktree 中 `tools/browser/node_modules` 属 gitignore 内容，本就不存在，干净基线同样如此，与本次改动无关。

## 3. 覆盖到的故障场景

Leader 退出后独立运行；双监管者争抢同一计划（输者 `NOT_OWNER` 且零副作用）；取消与进程树终止（Job 清空为证）；监管器强杀后重启（旧代次 `STALE_EXECUTOR_REFUSED`，计划转 `UNCERTAIN`，预算保持已结算）；崩溃窗口的人工结算（`launches_reserved == 1` 时只提建议不自动写库）；C01 隔离计划拒绝新执行者与新进程；外来句柄与跨代请求被拒；验签失败不确认启动；宿主判定超时。

## 4. 明确没有证明的

- 没有 OS 沙箱：本地档案 `LOCAL_JOB_ONLY`，`appcontainer=False`、`dedicated_principal=False`，文件与网络边界 `NOT_VERIFIED`。
- 没有真实模型验收：`model_requests=0`，子进程是固定脚本。
- 没有整机重启验收：只做了监管器进程强杀与重启。
- 没有在线 Worker 的身份与授权边界，故 `production` 保持 BLOCKED。

## 5. 复跑

```
$env:AGENTHUB_DATA_ROOT_MODE='test'
$env:AGENTHUB_TEST_DATA_ROOT='<新的绝对临时目录>'
Remove-Item Env:AGENTHUB_DATA_DIR -ErrorAction SilentlyContinue
& $py -B -m unittest tests.test_d04_runtime_supervisor
& $py -B audit/r17_d04/repro_live.py
```