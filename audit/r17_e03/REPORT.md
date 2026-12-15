# R17-E03 验收报告 — 隔离 TEST_ONLY 宿主

日期：2026-12-15
分支：`r17/e03-test-host`
基线：`c2edd6de5f4a09859710035ccd803cec22b6710c`
验收运行提交：`01a9bfda53bb10a8625cdd945efba5ce5e4296c0`（工作树干净）
解释器：CPython 3.12.10（`Python 3.12.10 (tags/v3.12.10:0cc8128, Apr 8 2025)`）
平台：Windows 11 10.0.26100

## 1. 结论

| 项目 | 结果 |
|---|---|
| D07 原始 19 例（合成 Provider） | **19 PASS / 0 FAIL / 0 BLOCKED / 0 ERROR** |
| E03 安全回归 | **15 PASS / 0 FAIL** |
| 相关产品单测（7 个模块） | **69 PASS / 0 FAIL** |
| 发行卫生 `release_guard --mode tree` | **ok=true, blocking=0** |
| 真实 Provider 验收 | **NOT_RUN** |
| 真实模型请求 / 真实账户访问 | **0 / NONE** |

六项 `RESOURCE_NOT_READY` 阻断全部消除，且没有放宽产品资源门禁：合成绑定在
生产模式下仍是 `selectable=NO`，无法获得执行资格。

## 2. 六项阻断的修复路径

| 用例 | 旧结果 | 新路径 |
|---|---|---|
| D01 成功派发 + 产物验收 | BLOCKED / RESOURCE_NOT_READY | 独立宿主 → synthetic discoverable 绑定 → trust root → daily admission → L01 → stub → 产物哈希验收 |
| D03 Worker 模型身份不符 | 同上，未启动 Worker | Worker 实际启动并报告错误模型，`MODEL_MISMATCH` |
| D04 Worker 超时 | 同上，未启动 Worker | Worker 启动，3s 超时终止，无伪造产物 |
| X01 跨进程授权/预算连续性 | 同上，未启动 Worker | 两个独立 MCP 进程连续启动，预算 3→2，第二个任务不是隐式重试 |
| B01 并行预算竞争 | 同上，未启动 Worker | 预算 1 对 2 个任务，在启动前拒绝 |
| B02 并行隔离/集成/回归 | 同上，未启动 Worker | 两个隔离 worktree 各启动一次，集成分支、回归 PASS、CANDIDATE_READY |

## 3. 19 例结果

| 用例 | 结果 | 耗时 | 关键事实 |
|---|---|---:|---|
| P01 握手/工具发现/ping | PASS | 0.50s | 9 个工具，协议 2025-06-18 |
| P02 非法 JSON-RPC/未知方法/工具 | PASS | 0.45s | -32700 / -32601，fail-closed |
| P03 缺数据根 | PASS | 2.66s | `DATA_ROOT_UNSET`，不落盘、不猜路径 |
| P04 本地检查守卫 | PASS | 0.78s | 0-token；危险命令/`-c`/路径逃逸被拒 |
| R01 `ah_status` 发现 | PASS | 4.12s | 主机/信任/预算/租约可读，`model_requests=0` |
| R02 产品形状 policy | PASS | 4.29s | 无 `default_project` 也不崩溃 |
| R03 本地优先 | PASS | 2.66s | 0 次 Worker 启动 |
| R04 fastpath | PASS | 0.18s | format/local，fix/model，run_only/local |
| R05 A02 绑定 | PASS | 0.34s | 精确/缺失/歧义/碳路由 |
| D01 成功 + 产物 | PASS | 4.06s | `RESULT_READY`，产物哈希匹配，`test_only=true`，`evidence_tier=SYNTHETIC`，daily used=1 |
| D02 有回执无产物 | PASS | 3.75s | `ARTIFACT_MISSING`；Worker 实际到达 1 次 |
| D03 模型身份不符 | PASS | 4.21s | `MODEL_MISMATCH`；Worker 实际到达 1 次 |
| D04 超时 | PASS | 7.70s | `TIMEOUT`；单次启动；无产物 |
| D05 有产物无回执 | PASS | 3.99s | `INVALID_JSON`；Worker 实际到达 1 次 |
| D06 身份伪造 | PASS | 4.80s | 碳路由/越权项目/禁用客户端全部 BLOCKED，0 次启动 |
| X01 跨进程连续性 | PASS | 6.11s | 两次 `RESULT_READY`，预算 remaining=2，spent=1 |
| B01 预算竞争 | PASS | 4.34s | `INSUFFICIENT_LAUNCH_BUDGET`，0 次启动 |
| B02 并行集成 | PASS | 10.83s | 2 次启动；分支 `agenthub/parallel-*`；回归 `PASSED`；`CANDIDATE_READY` |
| G01 UNCERTAIN | PASS | 0.39s | `can_replay=false`，`UNCERTAIN_REPLAY_FORBIDDEN` |

D02/D03/D05 增加了 `worker_reached` 判据，防止在启动前被门禁拒绝时“空过”。
这是加强断言，不是降低断言。

## 4. 安全回归（15 例）

| 测试 | 断言 |
|---|---|
| `test_valid_manifest_is_discovery_only` | synthetic 行 `resolve_binding(test_only=True)` 可选；`test_only=False` 必得 `RESOURCE_NOT_READY` |
| `test_profile_enables_only_registered_synthetic_provider` | 只对 manifest 中 provider 返回 True；codex/doubao/antigravity/workbuddy 均为 False |
| `test_credentials_are_rejected` | 顶层 `api_key`、worker `token` 均拒绝 |
| `test_real_service_identity_is_rejected` | 非 `synthetic.*` service id 拒绝 |
| `test_worker_outside_case_is_rejected` | 工作区外脚本拒绝 |
| `test_hash_mismatch_is_rejected` | 脚本 SHA-256 不符拒绝 |
| `test_relative_paths_are_rejected` | data_root / project / worker 脚本为相对路径时拒绝 |
| `test_wrong_data_root_is_rejected` | manifest 与解析出的 test 根不一致拒绝 |
| `test_worker_environment_excludes_real_credentials` | `ANTIGRAVITY_CSRF_TOKEN`、`OPENAI_API_KEY` 等不进入 Worker 环境 |
| `test_valid_root_is_accepted` | `--check` 通过，tier=TEST_ONLY |
| `test_missing_test_mode_is_refused` | 无 `AGENTHUB_DATA_ROOT_MODE=test` → rc=2，无 stdout |
| `test_missing_manifest_is_refused` | 无 manifest → rc=2 |
| `test_data_root_inside_app_is_refused` | 根在应用内 → rc=2 |
| `test_request_fields_cannot_enable_test_only` | 产品入口收到 `test_only/execution_tier/allow_test_host/synthetic` 仍 BLOCKED / RESOURCE_NOT_READY，0 次启动 |
| `test_receipt_stays_synthetic` | 真实派发回执 `test_only=true`、`evidence_tier=SYNTHETIC`、`production_eligible=false`、`service_id=synthetic.*`、`model_requests=0` |

## 5. 关键证据

证据包（仓库外）：`<evidence>\r17-e03-test-host-20261215-final\`

- `transcripts/*.log`：19 例的原始 stdio 记录，每份首行记录实际启动 argv 与
  `host_tier`（TEST_ONLY / PRODUCTION）。
- `evidence/*.json`：逐例判据与结果。
- `RESULTS.json`：19 例汇总；`commit=01a9bfd`、`git_status=[]`（干净树）。
- `security-tests.log`：15 例安全回归原始输出。
- `related-unit-tests.log`：69 例相关单测原始输出。
- `release-guard.json` / `.log`：发行卫生门禁。

重点回执：

- D01：`service_id=synthetic.antigravity-cli.gemini-4-neon-high`，
  `test_only=true`，`evidence_tier=SYNTHETIC`，daily used=1，产物哈希匹配。
- D04：`TIMEOUT`，`launch_started=true`，`model_requests=0`，无产物。
- X01：第一次后 `launch_budget.remaining=2, spent=1`；第二个进程成功，
  两次 distinct launch。
- B02：两个 Worker 均为 `RESULT_READY` / `test_only=true`，集成分支
  `agenthub/parallel-1f7e9bff2b3820b4`，回归 `PASSED`，`CANDIDATE_READY`。

## 6. 设计要点

- **独立启动器**：`src/agenthub_workers/agenthub_mcp_test_host.py`，只接受
  `AGENTHUB_DATA_ROOT_MODE=test` + 外部 test 根 + 密封 manifest。
- **宿主端依赖注入**：`src/agenthub_orchestration/host_profile.py`；
  `Invocation(profile=...)` 是唯一选择点，JSON-RPC 参数不参与。
- **仅测试资源注册**：`synthetic.*` 行仅 `discoverable=YES`；
  `selectable/executable/execution_verified=NO`，生产门禁必失败。
- **正常业务链路**：E03 profile 走 `execute_owner_step`，日常准入、预算、
  L01、产物、取消/超时/UNCERTAIN 均为产品代码；只有 Worker 和资源行是合成的。
- **产品默认不变**：`agenthub_mcp.main()` 永远 `serve(ProductHostProfile())`；
  `host_test_only` 生产恒 False。

详见 `audit/r17_e03/README.md`。

## 7. 真实 Provider 状态

`NOT_RUN`。本任务不启动真实 provider 二进制、不访问模型端点、不使用订阅或账户。
合成回执全部带 `test_only=true` 与 `evidence_tier=SYNTHETIC`，不得当作真实验收。
见 `REAL_PROVIDER_STATUS.json`。

## 8. 复现

```powershell
# CPython 3.12.10
$env:PYTHONPATH = "$PWD;$PWD\src"

# 19 例（外部证据目录）
& <python-3.12.10> -B -X utf8 -m audit.r17_d07.runner `
  --out <evidence-dir> --strict

# 安全回归
& <python-3.12.10> -B -X utf8 -m unittest `
  tests.test_e03_test_host_security -v

# 相关单测
& <python-3.12.10> -B -X utf8 -m unittest `
  tests.test_r17_b01_runtime tests.test_r17_b02_stdio `
  tests.test_r17_orchestration_core tests.test_r17_b01_resources `
  tests.test_v052_agenthub_mcp tests.test_v053_mcp_ergonomics `
  tests.test_r17_d01_d07_followups
```

## 9. 限制

- 19/19 只证明合成 Provider 的端到端链路；真实 Provider 仍需单独授权与验收。
- 隔离边界在进程/数据根/资源注册层；没有做 OS 级网络隔离。合成 Worker 是
  case 工作区内的 Python stub，产品不会向它注入真实凭证。
- 合成派发仍消耗 **test 数据根内**的日常/启动预算，这是为了走真实准入链路；
  不会读写生产数据根。