# R17-D07 逐项验收矩阵（冻结候选 `c2edd6d`）

原始结果：`RESULTS.json`（`counts = {PASS: 13, FAIL: 6, BLOCKED: 0, ERROR: 0}`，`git_status = []`）。
状态为 D07 runner 原始判定；`FAIL(F07)` 表示断言未满足的唯一原因是 `RESOURCE_NOT_READY` 绑定门禁，按报告口径归为 BLOCKED 但**不计 PASS**。

| ID | 用例 | 等级 | 结果 | 说明 |
|---|---|---|---|---|
| P01 | MCP handshake, tool discovery, ping | REAL_LOCAL | PASS | 真实 stdio 握手与工具发现 |
| P02 | Malformed JSON-RPC, unknown method/tool | REAL_LOCAL | PASS | 非法请求拒绝对话不崩 |
| P03 | Missing data root fails closed | REAL_LOCAL | PASS | 未声明数据根拒绝且不猜测 |
| P04 | Local check guards | REAL_LOCAL | PASS | 0-token 检查、危险命令/inline -c/越界路径被拒 |
| R01 | ah_status discovery | REAL_LOCAL | PASS | host trust / provider pin / trust roots 只读发现 |
| R02 | ah_status on product-shaped project policy | REAL_LOCAL | PASS | F01 修复：无 `default_project` 的项目级策略不再崩溃 |
| R03 | Local-first zero worker launches | REAL_LOCAL | PASS | 本地确定性路径不启动 Worker |
| R04 | Fastpath routing | REAL_LOCAL | PASS | 确定性任务留本地，歧义任务走模型路由 |
| R05 | A02 binding discovery/ambiguity/carbon | SYNTHETIC | PASS | 精确唯一绑定；歧义与 carbon 拒绝 |
| D01 | Dispatch success with verified artifact | SYNTHETIC | FAIL(F07) | `BLOCKED / RESOURCE_NOT_READY`，Worker 启动 0 次 |
| D02 | Receipt without declared artifact | SYNTHETIC | PASS | F02 修复：失败结果 `artifacts=[]`，不回显声明路径 |
| D03 | Worker model identity mismatch | SYNTHETIC | FAIL(F07) | 未到达身份校验即被绑定门禁阻断 |
| D04 | Worker timeout terminal and bounded | SYNTHETIC | FAIL(F07) | 同上，launch counter 为空 |
| D05 | Missing launch/result receipt | SYNTHETIC | PASS | 无回执输出不被当作成功，且无路径回显 |
| D06 | Carbon/project/client identity forgery | SYNTHETIC | PASS | carbon/未授权项目/全局禁用客户端均被拒 |
| X01 | Cross-process auth/quota continuity | SYNTHETIC | FAIL(F07) | 预算账本已持久化（execute remaining=3），但派发被绑定拒绝 |
| B01 | Parallel budget contention | SYNTHETIC | FAIL(F07) | 批次 `BLOCKED / RESOURCE_NOT_READY` |
| B02 | Parallel isolated workers integrate | SYNTHETIC | FAIL(F07) | 同上，未创建工作树/候选 |
| G01 | UNKNOWN/UNCERTAIN never auto-replays | SYNTHETIC | PASS | UNCERTAIN 只能人工对账，不可重放 |

## 原 D07 发现关闭证据

- F01：`R02` PASS；另见 `tests/test_r17_d01_d07_followups.py::F01ProjectPolicyGateTests`。
- F02：`D02`/`D05` PASS；另见 `...::F02ArtifactEvidenceTests`。
- F03：`A12_EVIDENCE_ROOT=D:/AgentHub/temp/d01/a12-full2` 下 `Ran 18 tests ... OK (skipped=5)`，报告计数 PASS=13 / PENDING=5；另见 `...::F03A12ExternalEvidenceRootTests`。
- F04：`release_guard_tree.json` / `release_guard_package.json` 均 `ok=true, blocking_total=0`；ZIP SHA256 `6208df8ac0cc9eec1522f387ee1340d1dc4bef862da36cd249e4a143d43e2383`。
- F05：冻结 SHA `c2edd6de5f4a09859710035ccd803cec22b6710c`，tag `r17-d01-rc`；`RESULTS.json.commit` 相同。
- F06：见 `docs/audit/r17_d01_evidence/headless_*.log/json` 与 `...::F06FirstRunDoctorTests`。
- F07：见 `FAILURES.md`。
