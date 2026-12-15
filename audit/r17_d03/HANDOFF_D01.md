# D01 总集成交接 — WorkBuddy 安全双通道（R17-D03）

交付物：`D:\AgentHub\dev\r17-d03-workbuddy-final`，分支 `r17/d03-workbuddy-final`，基线 `723eb9e`，**未 push**。
完整报告：同树 `R17-D03.md`。设计细节与逐条安全检查见该文件 §2/§3。

## 1. D01 需要合入什么

只合这一个分支。它已经包含 A10-R5（`fed86ca`）与 C04（`e77e86e`）两个成果的全部内容，**不要**再单独合那两个分支，否则 `workbuddy_cn_canary.py` 会再次冲突。

合入顺序建议：D03 → 其它 C 系分支。D03 只改了 WorkBuddy 相关文件 + `VERSION.json` + `owner_lease.py`，与 B01/B03/B06 的共享面只有 `owner_lease.py`（新增 `lease_id` 精确撤销参数，向后兼容）和 `broker_port.py`（新增 `data_root` 关键字参数，默认沿用 broker 属性）。

## 2. 合入后必须跑的验证

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
$env:AGENTHUB_DATA_DIR="$env:TEMP\ah_d01_dataroot"
$env:PYTHONPATH='.;client_integration/src;client_integration/vendor/task27_src;tests;client_integration/tests'
$py = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"

& $py -X utf8 -m unittest test_r17_workbuddy_dual_channel test_r17_workbuddy_cn_canary `
  test_r17_workbuddy_cn_descriptor test_r17_d03_workbuddy_final test_workbuddy_headless `
  test_personal_local test_client_integration test_r17_resource_binding `
  test_r17_orchestration_core test_v052_trust_tiers test_v05_execution_tiers   # 期望 128 OK

& $py -X utf8 audit\r17_c04\tests\test_c04_security.py                          # 期望 8 OK
& $py -X utf8 audit\r17_c04\tests\test_a10_audit.py                             # 期望 6 OK
& $py -X utf8 -m unittest discover -s tests -t .                                # 期望 985 tests, 4F/4E/5S（与 723eb9e 同一组）
```

全量回归里那 4F/4E 与 WorkBuddy 无关（`test_ae05_n03_mcp_clients`、`test_n05_cost_mode` 导入、`test_v053_mcp_ergonomics` 许可证守卫、`test_final_packaging` 厂商快照、`test_p03_usability` 缺 `.venv` 的夹具），在基线 `723eb9e` 上逐条一致。若 D01 环境缺 `AGENTHUB_DATA_DIR`，`test_n01_runtime` 会额外失败 3 项——那是环境缺省数据根，不是代码问题。

## 3. 产品形态（对上层可见的行为）

| 路线 | client_id | adapter | 能力 | 默认 |
| --- | --- | --- | --- | --- |
| Model-only | `workbuddy-cn-http` | `WorkBuddyHttpModelAdapter` | 纯文本 / 结构化 JSON，拒绝文件编辑（`PERMISSION_DENIED`） | `enabled=false`, `real_status=NOT_PROVEN` |
| Agent Runtime | `workbuddy-cn` | `WorkBuddyHeadlessAdapter` | 文件编辑 / 工程任务（`--permission-mode default`） | 同上 |

两条路线的授权、执行资格、模型绑定、验收证据互不相通：`canonical_provider` 分开，资源绑定分开，费用审批按 channel + client + model + execution_form 钉死，Canary A 的签名证据只能授权一个 Canary B 作用域。

## 4. 真实执行前必须补的三件事（D01 不能代签）

1. **签名费用边界审批**。所有者在本机私钥环境下调用：

   ```python
   from agenthub_workers.cost_boundary import write_cost_boundary_approval
   write_cost_boundary_approval(
       data_root=<显式数据根>,
       channel="model_only_http" | "agent_runtime_cli",
       client_id="workbuddy-cn-http" | "workbuddy-cn",
       model="<具体模型>",
       execution_form="model_only" | "agent_runtime",
       approved_by="<所有者身份>",
       server_side_cap={"verified": True, "kind": "requests", "value": 1,
                        "evidence_ref": "<上游合同/限流证据>"},
       max_requests=1, max_cost_usd=None,
   )
   ```

   拿不到可验证的服务端上限时，只能改签 `owner_accepted_unbounded_risk=True` 的**风险豁免**，并接受"费用仍未知"。调用方自填布尔值一律无效。

2. **一次真实、有界、单次的验收执行**（Canary A → 复核 → Canary B），人工在场，失败即停，不重试不退款。
3. **上游计量**：`actual_model_requests` / `actual_cost_usd` 只有在服务端给出可信计量后才允许从 `UNKNOWN` 升级；代理自报值不得直接采信。

## 5. 明确禁止

- 不要 push 任何分支。
- 不要为"让测试变绿"去改 `audit/r17_c04/*` 的断言或放宽 `canary_gate` / `cost_boundary` 的签名校验。
- 不要重新执行 Canary A、Canary B 或真实 HTTP 生成来"验证合并"。
- 不要把 `client_integration/configs/workbuddy-cn-*.service.json` 的 `enabled`/`real_mode` 打开后再提交。
- 不要回退 `VERSION.json`：新增源码后 `source_digest` 必须刷新，否则 N01 doctor 判源码被改。

## 6. 若需要回退

最小回退面是 `agenthub_workers/cost_boundary.py` + 三处接入（`workbuddy_cn_canary.check_canary_preflight` 第 8 门、`workbuddy_http._check_cost_boundary`、`build_next_real_acceptance_plan`）。注意回退会重新打开"调用方自填布尔值即可解锁真实生成"的口子，不建议在真实凭据就位后回退。