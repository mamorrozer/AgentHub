# R17-C03 — 可信身份与执行证据

## 根因

B07 F8 与 A12-005B 是同一信任边界缺陷的两个表现：**契约层把调用方声明字段
当成权威事实**。

- F8（`docs/audit/r17_b07/REPORT.md:247`）：`LIGHTWEIGHT_INVOKE` 的 owner 路径中，
  `authority.approval_epoch` 与 `HostAttempt.current_epoch` 同时为 `None` 时，
  `None == None` 通过 epoch 比较，dispatch 被调用。
- A12-005B（`tests/A12_ACCEPTANCE_MATRIX.md:21,37`）：调用方自填
  `test_only=False` + `evidence_tier=REAL_VERIFIED` + 任意 evidence 数组，
  即可通过 `_validate_verification`，构造看似"已验证"的结果。

## 修复边界

只在 `agenthub_orchestration` 内改动，不修改 Engine 恢复、L01 预算结算或
Worker MCP 公共入口，不建立第二套授权系统。

1. **契约层 = 结构校验**（`contracts.py`）
   - `_validate_authority`：非 `TEST_ONLY` 的 `prepare/start` 必须携带非空
     `approval_epoch`（F8 封堵）。
   - `_validate_verification`：`execution_verified` / `auto_executable` /
     `production_eligible` / `REAL_VERIFIED` 断言，只有在提供通过验签的
     `attestation` token 时才被接受。调用方自填字段 + 任意 evidence 一律
     `UNVERIFIED_CLAIM_FORBIDDEN`。

2. **权威事实验证层**（新增 `evidence.py`）
   - 复用现有 `agenthub_workers.host_trust` / `key_provider` 的 Ed25519
     authority key（与 owner lease / trust root 同一把宿主权威密钥），
     `authority_key_id` 必须与当前 trust manifest 一致。
   - 独立域分离 `AH-R17-EXECUTION-EVIDENCE-v1`，与其它签名域隔离。
   - all-fields-bound：attestation body 绑定身份、project_root、
     execution_tier、approval_epoch、result_status、artifacts_digest。
   - 有效期上限 24 小时，防旧证据无限复用。
   - `verification_from_attestation` 对签名做自包含复验，截取 body 去签名
     无法铸造 REAL_VERIFIED。

3. **运行层 epoch 门控**（`runtime.py`）
   - 非 TEST_ONLY：要求 `epoch` 与 `grant.current_epoch` 均为非空字符串且
     相等；任一为 `None` 直接 `APPROVAL_EPOCH_REQUIRED`。

## 合成测试兼容

- `TEST_ONLY` 路径保留：`approval_epoch=None` 合法，
  `verification` 仍为 `SYNTHETIC`，`execution_verified` 恒为 False。
- 合成测试通过 `issue_execution_attestation(signing_key=<注入密钥>)` 生成
  签名证据，用 `patch.object(evidence_mod, "_authority_public_keys")`
  注入权威公钥；不触碰真实 trust 授权、不发起 Provider 请求。
- 旧接口 `make_result_contract` / `validate_result_contract` 增加可选
  `attestation` 参数，默认行为不变。

## 回归证据（Python 3.12.10）

```
AGENTHUB_DATA_ROOT_MODE=test AGENTHUB_TEST_DATA_ROOT=<隔离临时根> \
python -B -X utf8 -m unittest \
  tests.test_r17_orchestration_core tests.test_r17_b01_runtime \
  tests.test_r17_b01_resources tests.test_r17_b01_local \
  tests.test_r17_resource_binding tests.test_r17_c03_trusted_evidence \
  tests.test_v051_provider_verification tests.test_v052_trust_tiers
```

结果：90 项全部通过（SYNTHETIC，0 真实 Provider 请求）。

新增 `tests/test_r17_c03_trusted_evidence.py` 20 项，覆盖：
F8 原始复现（dispatch 不被调用）、A12-005B 伪造证据、缺签名、伪造签名、
过期审批、跨项目身份、跨任务 token 复用、产物篡改、过期 attestation、
不可信 key id、截取签名 body 伪造、TEST_ONLY 合成兼容。
