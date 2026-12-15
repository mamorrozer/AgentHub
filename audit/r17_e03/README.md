# R17-E03 — 隔离 TEST_ONLY 宿主

状态：实现完成；D07 原始 19 例在合成 Provider 上 19/19 PASS；真实 Provider 验收
`NOT_RUN`（本任务不调用真实模型或真实账户）。

## 1. 问题

D07 冻结候选上 13 PASS / 6 FAIL。六项失败全部在
`src/agenthub_orchestration/mcp_runtime.py` 的同一点被拒绝：

```python
def host_test_only(provider):
    return False
```

合成 Worker 因此进入产品的真实资源资格门禁（A02），在 Worker 启动前得到
`RESOURCE_NOT_READY`。直接让 `host_test_only` 返回 True 会放宽产品门禁，不可接受。

## 2. 架构

E03 把“测试宿主”做成独立进程 + 宿主端依赖注入 + 仅测试资源注册，产品的生产
默认路径不变。

```
MCP stdio client
      │  JSON-RPC（没有 test_only / execution_tier / synthetic 开关）
      ▼
┌─────────────────────────────────────────────────────────────┐
│ 产品入口 agenthub_mcp.main()                                │
│   → serve(ProductHostProfile())                             │
│                                                             │
│ E03 入口 agenthub_mcp_test_host.main()                      │
│   → 校验 test 数据根 + 密封 manifest                        │
│   → serve(SyntheticHostProfile(...))                        │
└─────────────────────────────────────────────────────────────┘
      │ HostProfile（进程构造参数，唯一选择点）
      ▼
Invocation(profile=...) → WorkerExecutor(test_owner_admission=...)
      │
      ├─ 生产：真实 A02 绑定快照 + 完整资源门禁
      └─ E03：synthetic.* 绑定快照（仅 discoverable=YES）
               │
               ▼
        真实日常准入 → L01 bridge → 测试 broker → Python stub Worker
               │
               ▼
        RESULT / receipt：test_only=true, evidence_tier=SYNTHETIC
```

### 2.1 独立测试启动器

`src/agenthub_workers/agenthub_mcp_test_host.py`

启动前强制三条：

1. `AGENTHUB_DATA_ROOT_MODE=test`，且 `agenthub_data_root.resolve()` 接受
   `AGENTHUB_TEST_DATA_ROOT`（外部、与产品根不重叠、无生产 epoch）。
2. `AGENTHUB_E03_TEST_PROFILE` 指向 case 工作区内的密封 manifest。
3. manifest 中每个服务都是 `synthetic.*` Python stub，脚本位于 case 工作区且
   SHA-256 匹配；凭证形状字段一律拒绝。

`--check` 只做校验并输出一行 JSON，供安全回归使用。

### 2.2 宿主端依赖注入

`src/agenthub_orchestration/host_profile.py` 定义两个 profile：

| profile | `test_only()` | `bindings()` | 日常准入 |
|---|---|---|---|
| `ProductHostProfile` | 委托模块级 `host_test_only`（生产恒 False，保持可 patch） | 真实 `host_bindings()` | 仅真实 owner 路径 |
| `SyntheticHostProfile` | 只对 manifest 精确注册的 provider 返回 True | 只含 synthetic 行 | 走真实 daily admission |

`Invocation` 只从构造参数读取 profile；`agenthub_mcp.py` 的 JSON-RPC 处理链从不
读取请求字段来决定 profile。产品 `main()` 永远传 `ProductHostProfile()`。

### 2.3 仅测试资源注册

`SyntheticHostProfile.bindings()` 生成 A02 快照，但故意只让 `discoverable=YES`：

- `selectable/executable/execution_verified = NO`
- `dispatch_facts` 全部 false
- `auth_state/quota_state/execution_scope = TEST_ONLY`
- `synthetic=true`，`provenance=SYNTHETIC`
- `binding_key = synthetic.<provider>.<model>`

因此即使 TEST_ONLY 标志丢失，同一快照也无法通过生产 `resolve_binding` 门禁。
测试选择仍调用产品真实的 `resolve_binding(..., test_only=True)`，没有伪造选择器。

### 2.4 正常业务链路

E03 profile 设置 `test_owner_admission=True`，合成派发仍走
`execute_owner_step`：trust root、日常准入、预算预留/释放、L01 授权、尝试记录、
产物验收、取消/超时/UNCERTAIN 都使用产品代码。只有 Worker 本体和资源行是合成的。

## 3. 安全不变量

| 不变量 | 落点 | 回归 |
|---|---|---|
| 请求参数不能启用 TEST_ONLY | 产品入口只认 `ProductHostProfile`；handler 不读 `test_only` | `ProductBoundaryTests` |
| 测试环境没有生产执行资格 | synthetic 行 `selectable=NO`；生产门禁拒绝 | `test_valid_manifest_is_discovery_only` |
| 测试资源不接触真实模型/账户 | Python stub + 测试 broker + `env_allowlist`；真实凭证不进入子进程 | `test_worker_environment_excludes_real_credentials` |
| 合成与真实身份不混淆 | `synthetic.*` service id、`provenance=SYNTHETIC`、receipt `test_only=true`、`evidence_tier=SYNTHETIC` | `SyntheticReceiptTests` |
| 启动器 fail-closed | 非 test 根、缺 manifest、根在应用内、脚本越界、哈希不符、凭证字段 | `LauncherRefusalTests` / `ManifestBoundaryTests` |

## 4. 运行

要求 CPython 3.12.10，外部临时数据根（默认由 `CaseWorkspace` 在
`<repo-parent>/_d07_runtime/` 下创建并清理）。

```powershell
$env:PYTHONPATH = "$PWD;$PWD\src"
& $PYTHON -B -X utf8 -m audit.r17_d07.runner --out <evidence-dir> --strict
& $PYTHON -B -X utf8 -m unittest tests.test_e03_test_host_security -v
```

`<evidence-dir>` 是仓库外的证据目录；其中 `transcripts/*.log` 是原始 stdio 记录，
`evidence/*.json` 是逐例判据，`RESULTS.json` 是汇总。

## 5. manifest 形状

```json
{
  "schema": "agenthub.e03.synthetic-host/1",
  "tier": "TEST_ONLY",
  "synthetic": true,
  "data_root": "<external test root>",
  "project": "<case workspace>/project",
  "services": [{
    "provider": "antigravity-cli",
    "model": "gemini-4-neon-high",
    "service_id": "synthetic.antigravity-cli.gemini-4-neon-high",
    "worker": {"kind": "python_stub", "script": "<case>/stub_worker.py", "sha256": "<64 hex>"}
  }]
}
```

未知字段（包括任何 token/credential/account 形状）都会被拒绝。

## 6. 非目标

- 不修改冻结 tag，不 push。
- 不把 synthetic 行写入产品 `capability_matrix.json` 或真实数据根。
- 不声明真实 Provider 已验收；见 `REAL_PROVIDER_STATUS.json`。