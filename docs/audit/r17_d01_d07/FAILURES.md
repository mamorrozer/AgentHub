# R17-D07 失败与缺陷清单（冻结候选 `c2edd6d`）

## 1. 仍未解除：D07-F07（BLOCKED，非回归）

**现象**：6 个派发/并行类用例（D01、D03、D04、X01、B01、B02）的 MCP 返回均为：

```
status=BLOCKED  reason_code=RESOURCE_NOT_READY
orchestration.data.binding_code=RESOURCE_NOT_READY
launch counter 为空（Worker 从未启动）
```

**根因链**：

1. `src/agenthub_orchestration/mcp_runtime.py::Invocation.prepare` 对 `permission_state == "VERIFIED"` 的任务调用 `resolve_binding(host_bindings(), target, test_only=self.test)`。
2. `host_test_only(provider)` 在 MCP 宿主中恒为 `False`（注释明确：只有测试宿主能替换该端口，stdio 参数不可启用）。因此走 `test_only=False` 全量五级门禁。
3. `host_bindings()` 由 `agenthub_model_router.resource_binding` 读取产品树/数据根声明构建：
   - catalog 服务记录：`auth_state=UNVERIFIED`、`quota_state=UNKNOWN`、`execution_scope=NOT_RUN`；
   - `config/quota_policy.json`：`budgets` 未给出正数 execute 预算、`model_catalog` 与适配器状态未声明为真实可执行；
   - `adapters/client_integration/configs/clients.json`：`antigravity` 适配器未 `enabled/real_mode/real_preflight_approved`；
   - `paths.evidence_root()/capability_matrix.json` 不存在 → `REGISTRY_RECORD_MISSING`。
4. 在冻结树上直接计算 `host_bindings()`（未加任何夹具）得到该路由的等级码：`discoverable=YES`，`selectable=UNKNOWN`，`executable=NO`，`execution_verified=NO`，reasons 含 `ADAPTER_MODEL_UNBOUND, AUTH_UNVERIFIED, AUTO_EXECUTION_NOT_DECLARED, BUDGET_ZERO, EXECUTION_NOT_VERIFIED, QUOTA_UNKNOWN, REGISTRY_RECORD_MISSING, RUNTIME_EXECUTION_NOT_VERIFIED`。
5. D07 夹具提供的合成 pin（`AGENTHUB_AGY_EXE=python.exe`）、runtime probe、worker profile、项目预算 override 属于 L01 执行层输入，不会把上述 A02 绑定快照变为全 YES；产品也不会把合成二进制当成真实的 Antigravity 能力证据。

**为什么不能“修掉”**：

- 在 MCP stdio 路径上不存在经产品支持的测试宿主注入开关；`host_test_only` 硬编码为 `False`，无环境变量/参数可改。
- 要让合成 provider 通过绑定，只能改产品 `config/quota_policy.json`、`clients.json`、catalog 或 `resources.resolve_binding` 的判定，这会把真实资源门禁降级或伪造 Provider 身份，违反不放松安全门禁的红线，且属于验收方禁止的“修改产品 registry 伪造”。
- 本轮未发起任何真实模型请求。

**解除条件（保持 BLOCKED，等待所有者决定）**：

- （a）所有者明确授权一次有界、单次、可审计的真实 provider（`agy`/`codex`）调用；或
- （b）由产品所有者在测试宿主中新增显式的、仅测试环境可用的受支持路由注入能力（由实现方排期，不属于本轮验收补丁范围）。

## 2. 已在本轮关闭的原 D07 缺陷

| 编号 | 原现象 | 本轮证据（c2edd6d） |
|---|---|---|
| F01 | `ah_status` 对无 `default_project` 的项目策略抛 `ConfigError: unknown project: agenthub` | R02 PASS；实现 `provider_cli._codex_gate_for_project` 按项目名/显式默认/单项目解析，否则返回 `PROJECT_UNKNOWN` |
| F02 | 失败派发结果 `artifacts=[{path, sha256:null}]` 回显声明路径 | D02/D05 PASS；`l01.bridge._public_result` 只收录已验证产物，未采集时 `artifacts=[]` 且 `artifacts_state=NOT_COLLECTED` |
| F03 | A12 在合规数据根下因证据根/沙箱位于应用目录内而失败 | `A12_EVIDENCE_ROOT` 外部化后 `tests.a12.runner` 18 tests OK（13 PASS / 5 PENDING，0 FAIL） |
| F04 | 发行卫生门禁 MACHINE_PATH / VENDOR_MISSING | 冻结树 `release_guard --mode tree` ok=true blocking=0；stage package 模式 ok=true blocking=0 |
| F05 | 候选在验收期间漂移、无冻结版本 | 本地 tag `r17-d01-rc` 固定 `c2edd6de5f4a09859710035ccd803cec22b6710c`；D07 `RESULTS.json.commit` 与构建 ZIP 均绑定该 SHA |
| F06 | 安装器 WARN 与 doctor FAIL 不一致；无头向导阻塞 | 安装第 5 步与 `doctor --json` 统一为 WARN（`DATA_ROOT_UNSET`，next 指向 `wizard.cmd --data-root`）；`wizard --yes --data-root <外部>` 无 stdin 交互完成配置后 doctor PASS |

## 3. 已知但不在 D07 用例内阻塞判定的风险

- D03 真实 WorkBuddy CN 生成仍为 `BLOCKED / COST_BOUNDARY_UNKNOWN`（需所有者签署的 cost boundary 与真实预算，不在本轮验证范围）。
- D04 运行时监管器仍保留 14 条生产宿主阻断，当前隔离等级是 `LOCAL_PROCESS_ONLY`，不宣称 OS 沙箱或生产级隔离。
- 以上事实未被本轮任何集成修改消除，也不因 `release_guard`/测试通过而升级为已验证能力。
