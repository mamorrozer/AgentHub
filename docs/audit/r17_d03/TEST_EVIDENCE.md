# R17-D03 测试证据

全部为合成/离线：mock CLI 脚本、loopback 合成 HTTP 服务器、隔离数据根。**没有**真实模型请求、Canary A 重跑、Canary B 或账号/安装变更。

## 命令与结果

| 命令 | 结果 |
| --- | --- |
| `python -X utf8 -m unittest test_r17_workbuddy_dual_channel test_r17_workbuddy_cn_canary test_r17_workbuddy_cn_descriptor test_r17_d03_workbuddy_final test_workbuddy_headless test_personal_local test_client_integration test_r17_resource_binding test_r17_orchestration_core test_v052_trust_tiers test_v05_execution_tiers` | `Ran 128 tests … OK` |
| `python -X utf8 audit\r17_c04\tests\test_c04_security.py` | `Ran 8 tests … OK` |
| `python -X utf8 audit\r17_c04\tests\test_a10_audit.py` | `Ran 6 tests … OK` |
| `python -X utf8 -m unittest discover -s tests -t .`（本分支） | `Ran 985 tests` → 4 failures / 4 errors / 5 skipped |
| 同上，基线 `723eb9e` | `Ran 954 tests` → 4 failures / 4 errors / 5 skipped（同一组） |

前置环境：`PYTHONDONTWRITEBYTECODE=1`、`AGENTHUB_DATA_DIR=<临时目录>`、`PYTHONPATH=.;client_integration/src;client_integration/vendor/task27_src;tests;client_integration/tests`、CPython 3.12.10、cryptography 51.0.1、Windows。

## 全量回归未通过项（与基线逐条一致，均与 WorkBuddy 无关）

- `tests.test_ae05_n03_mcp_clients`：`ServerProfileTests` 2 errors + `LifecycleTests.test_diagnose_ok_after_generate` 1 failure
- `tests.test_n05_cost_mode`：模块导入失败（1 error）
- `tests.test_v053_mcp_ergonomics.test_mit_license_and_release_guard_unblocked`（1 error）
- `tests.test_final_packaging.test_snapshot_copies_only_verified_vendor_files`
- `tests.test_p03_usability`：`test_no_fail_in_merged_snapshot`、`test_preflight_passes_in_tree`（缺 `.venv` 的 doctor/preflight 夹具）

## 原始日志（本机，`evidence/` 在 `.gitignore` 内）

| 文件 | SHA-256 |
| --- | --- |
| `evidence/r17_d03/discover_b05_baseline.txt` | `1c2b8c3e54365b8ac9765019b80e87ba989fac52a70df01cbce4adaa51da3b45` |
| `evidence/r17_d03/discover_d03.txt`（未设数据根，含 3 项 N01 环境失败） | `b93b6589b0edd0dbac90c65e1e98191ebde334832c0ea97a3628b7a4dd0bf87c` |
| `evidence/r17_d03/discover_d03_dataroot.txt`（设数据根，最终结论依据） | `ce629cc2e7d3cced94a1c82e0e1badf9e2512355740e3ebbbf6b41447f9e9255` |

## 新增用例覆盖点（`tests/test_r17_d03_workbuddy_final.py`，19 项）

| 组 | 用例 | 覆盖 |
| --- | --- | --- |
| 费用边界 | `test_caller_booleans_are_never_proof` | 自填布尔值不产生任何效力 |
| | `test_approval_requires_host_trust` | 无 Host Trust 不能签发 |
| | `test_approval_must_authorise_something` | 空审批拒绝 |
| | `test_signed_server_side_cap_verifies_and_binds_channel_model` | 合法审批 + 跨通道/跨模型拒绝 + 越权声明 `CLAIM_MISMATCH` |
| | `test_waiver_approval_is_a_waiver_not_a_cap` | 豁免不等于服务端上限，且不能被声明成上限 |
| | `test_tampered_and_expired_and_foreign_root_approvals_fail` | 改值/过期/跨数据根复制全部失败 |
| | `test_approval_dir_is_inside_the_explicit_data_root` | 存储位置必须显式 |
| 预检接入 | `test_preflight_uses_signed_approval_and_keeps_proof_unknown` | 合法审批解除阻断但仍 `provider_request_count_proof=UNKNOWN` |
| | `test_preflight_blocks_without_an_approval` | 只有布尔值时 `COST_BOUNDARY_UNKNOWN` |
| | `test_preflight_blocks_on_channel_mismatch` | 通道钉死 |
| 一次性复用 | `test_scope_fingerprint_separates_root_dir_and_model` | 四元作用域指纹 |
| | `test_consumed_scope_is_not_reopened_by_new_work_dir_or_model` | 合成真实 Canary A 全流程后跨目录/跨模型复用失败，且 `overall=NOT_PROVEN` |
| HTTP 门禁 | `test_real_mode_boolean_claim_is_blocked_and_sends_nothing` | 真实模式只有布尔值 → BLOCKED，0 请求 |
| | `test_real_mode_needs_an_explicit_data_root` | 无数据根直接拒绝 |
| | `test_real_mode_unlocks_only_with_a_signed_route_scoped_approval` | 签名审批解锁、CLI 审批不能解锁 HTTP |
| 验收计划 | `test_plan_is_blocked_without_signed_approvals` / `test_plan_unlocks_per_route_only` | 默认 BLOCKED，按通道解锁 |
| CLI 能力 | `test_canary_a_fails_closed_when_cli_advertises_tools` / `test_canary_a_passes_when_no_tools_are_advertised` | 工具能力冲突即不通过 |