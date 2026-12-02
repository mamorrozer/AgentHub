# WorkBuddy、隔离与性能采集

## WorkBuddy 交接状态

`workbuddy-manual` 只负责文件运输，默认 `MANUAL_REQUIRED`，不启动模型。`prepare` 创建独占目录和不可覆盖请求，包含完整 task/plan/step/run/attempt/client/model 身份、输入哈希、请求哈希与结果模板。`import` 逐项核对身份、请求、输入、输出哈希，拒绝路径逃逸、链接和重复提交；结果固定 `REVIEW_REQUIRED`，随后由现有独立 review 和 Leader 接受流程处理。它不伪造官方 API 终态、自动派发、MCP submission 或模型来源。

当前只允许合成输入。任务包不得含真实项目根目录、Leader DB、授权记录或原始证据的读取权限。没有 OS 隔离证据前，真实项目另行明确批准。

### 最小一次人工操作

在已登录 WorkBuddy 中新建独立任务，仅打开导出的任务包；粘贴 request.json 中 prompt，保留客户端原权限提示；结果存入 outputs/，把 result.template.json 填为 result.json（真实操作者、实际可获取 session/model、产物路径和 SHA-256；未知填写 UNKNOWN）。用户仅完成该客户端操作，AgentHub 完成其余校验。读取到文件不代表真实 WorkBuddy 已执行；报告仍须保留实际人工来源和独立审查证据。

```powershell
# identity.json 必须精确含 leader_task_id/plan_id/step_id/run_id/attempt_id/client_id/model_id。
# client_id 固定 workbuddy-manual；model_id 未确认时为 UNKNOWN。
python tools/workbuddy_handoff.py prepare C:/SyntheticProject/wb-task --identity identity.json --prompt prompt.txt --input input.txt
python tools/workbuddy_handoff.py import C:/SyntheticProject/wb-task --request-sha256 <prepare返回的哈希>
# UNCERTAIN 禁止自动重放；人工仅确认已有结果后允许导入，并不授权新模型启动。
python tools/workbuddy_handoff.py uncertain C:/SyntheticProject/wb-task --actor leader --note "客户端完成状态不明"
python tools/workbuddy_handoff.py reconcile C:/SyntheticProject/wb-task --actor leader --note "已核查已有产物，允许导入审查"
```

### 官方 API

参考官方 [第三方应用与 OAuth](https://open.workbuddy.cn/docs/third-party-app)、[Open API](https://open.workbuddy.cn/docs/openapi)。现有 `contrib/workbuddy-openapi` 支持 Local Assistant 状态/发消息/历史候选；没有可靠单任务终结事件时只保留 message_id/增量消息，不升级 COMPLETED。真实 OAuth/API 本轮未运行。正式 API 若需应用注册与 scope 审批，先由用户在开放平台完成第三方应用登记，再一次浏览器 OAuth 授权；仅申请 `user.localassistant.readable`、`user.localassistant.invokable`，凭证留在服务端，不能填入源码/交接包/日志。人工文件路线无需 OAuth 注册。

## OS 隔离

状态 `NOT_VERIFIED`。`Prepare-IsolationExperiment.ps1` 只生成方案，不创建账户或改 ACL。管理员获明确系统变更授权后，优先选择专用标准测试账户、仅合成工作区、保护的 synthetic Leader/authority/evidence sentinels、ACL 备份和完整回滚。现有 VM 可作为替代，但须记录禁用共享目录、剪贴板、拖放及不必要直通的配置。

`Test-OSIsolation.ps1` 必须在批准的 runner 身份下手工运行，核对身份、允许工作区读写正控以及受保护文件读取负控。只有实际 `UnauthorizedAccessException` 计拒绝；文件不存在、共享冲突和不可达不能冒充 PASS。该脚本不修改账户/ACL，也不证明网络、注册表或进程隔离。WSL 工作目录分离不能单独作为宿主文件安全边界。

## 性能

`tools/collect_telemetry.py` 只读现有 ledger + PlanStore + supervisor launch，复用 `profiles/initial_profile.json`，不新发模型请求。实际客户端处理合成输入标 `BENCHMARK_MEASURED`，用户速度观察仍为 `USER_OBSERVED`，不混入测量统计。持久化执行模式、launch run/attempt 和准确终结时间不足时排除并说明原因；Mock 不进实测。

采集 `queue_wait_ms`（reservation创建→process launch）、`execution_ms`（process launch→step结束，包含客户端退出后的本地验证）、`end_to_end_ms`、独立 acceptance、重做次数、失败原因、client/model/effort、可用 usage/cost。首响应延迟、用量或费用取不到时为 null/UNKNOWN，不从文本长度推测。execution success 不等于 acceptance。只有 review status 加匹配哈希的 review evidence 才填 acceptance。

```powershell
python tools/collect_telemetry.py --ledger C:/SyntheticProject/state/ledger.sqlite3 --runtime-root C:/SyntheticProject --plan-store C:/SyntheticProject/state/plans/plan_state.sqlite3 --output profile.json --workload synthetic --task-class review --complexity bounded --effort low
```

外部独立 Codex reviewer 可用 `record_agent_measurement.py --profile ... --evidence ... --output ...` 追加真实 client wall time；evidence JSON 必含 run_id、attempt_id、client_id、agent、model、effort、client_version、started_at、finished_at、task_class、complexity、client_source、outcome（SUCCESS/FAILURE/UNCERTAIN），可加 queued_at、model_request_parameters、failure_reason、rework_count。其 acceptance 默认为 null，且不创建自动派发或模型 usage 证明。

所有路由仅建议。安全、权限、任务能力和预算先于速度；延迟中位数至少 3 个样本，P95 至少 20 个，不能拿单样本给 Agent 排名。
