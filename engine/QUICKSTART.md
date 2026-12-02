# AgentHub v0.3.2 快速开始

统一入口：`agenthub.py`；Windows 包装：`AgentHub.ps1`。Python 3.10+，仅使用标准库。

## 1. 创建独立合成软件项目

```powershell
$env:AGENTHUB_PYTHON = '<user-profile>\.workbuddy\binaries\python\versions\3.13.12\python.exe'
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project init
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project doctor
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project plan
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project dry-run
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project run
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project status
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project review
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project export
```

`init` 要求空目录，生成 `src/pricing.py`、`src/test_pricing.py`、需求、独立计划与 `.agenthub/config.json`。默认模型预算为 **0**；`run` 使用既有 PlanRunner 执行需求哈希验证与真实本地 Python 测试。结果保持 `COMPLETED_REVIEW_REQUIRED`，不会把 L0 成功当作独立 Agent 审查。

数据库、授权记录和运行证据全部由已有组件管理在项目 `.agenthub/` 下。用户仅需选择项目目录；`export` 输出 `reports/<plan_id>.json/.md`。`doctor` 不启动模型；安装状态、配置 gates、额度可用性分开呈现。

## 2. 计划与输入快照

```powershell
# 修改 src 后创建新计划；旧计划、输入和证据保留。
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project plan --create --id P-SOFTWARE-02
# 或加载既有完整 PLAN.json（必须符合原 PlanRunner 契约与哈希要求）。
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project plan --load D:\path\PLAN.json
```

配置模板见 `configs/project.example.json`。默认 `adapter=local`；若使用 Doubao 或 OpenCode，需显式设置 `adapter=doubao-cli` 或 `opencode-cli`、`adapter_config`、`models_path` 并预先提供现有 gate 所要求的精确 allowance，包装器不会创建隐含授权。OpenCode 的免费模型配额不足会保留不确定状态并停止；不得通过修改配置自动重试。WorkBuddy 的官方终态未确认，使用半自动文件交接路线。

## 3. 接受、拒绝与有界整改

`review --action accept/reject` 必须提供外部审查证据文件。证据 JSON 使用现有 `ah-plan-review-evidence/1`，精确绑定 `plan_id`、`plan_sha256`、`step_id` 和 `artifact_sha256`：

```json
{
  "schema": "ah-plan-review-evidence/1",
  "plan_id": "P-SOFTWARE-01",
  "plan_sha256": "填写 status 对应的实际 SHA-256",
  "step_id": "STEP-02",
  "artifact_sha256": "填写 status 对应的实际 SHA-256",
  "reviewer": {
    "id": "independent-reviewer",
    "display_name": "实际 reviewer 的身份或会话",
    "kind": "human",
    "relationship": "INDEPENDENT_REVIEWER"
  },
  "review": {
    "conclusion": "REJECTED",
    "notes": "实际结论与依据；不得使用生成者自我评分替代审查",
    "reviewed_at": "实际审查时间",
    "findings": [{"severity": "P1", "detail": "具体可复现问题"}]
  }
}
```

接受证据的结论改为 `ACCEPTED`，允许 `findings=[]`。保留实际 reviewer、客户端、模型请求参数与原始输出等附加字段；包装器不伪造这些信息。reviewer 字符串校验属于本地声明绑定，**不是身份认证**。

```powershell
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project review --action reject --step STEP-02 --by independent-reviewer --reason '具体拒绝原因' --evidence D:\path\rejected-review.json
# 修改当前项目 src 中的实现和测试，保留被拒绝的旧快照。
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project review --action remediate --step STEP-02 --by independent-reviewer --reason '修复具体问题' --budget 0
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project run
# 新产物必须重新审查，证据绑定新 plan/artifact 哈希。
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project review --action accept --step STEP-02 --by independent-reviewer --reason '独立复验通过' --evidence D:\path\fresh-accepted-review.json
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project export
```

整改创建独立 PlanRunner 计划，记录父计划/步骤/产物哈希，独立模型预算固定为 0，最多 1 次，禁止嵌套整改；第二次创建被阻断。创建过程使用现有 PlanStore lease 避免并发超额。此默认软件路线是本地合成试点；真实模型整改必须另外提交精确授权计划与独立预算。

## 4. 不确定状态

```powershell
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project reconcile
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project reconcile --action recover-orphan --step STEP-02 --by user --reason '调度进程已退出'
.\AgentHub.ps1 --project <dev-root>\lab\my_synthetic_project reconcile --action revalidate --step STEP-02 --run-id ACTUAL_RUN_ID --by user --reason '只复验现有证据'
```

预算人工对账：`reconcile --action budget --step ... --attempt-id ... --run-id ... --started yes|no --evidence path.json --by ... --reason ... [--pid ...]`。对账只结算现有运行证据，不触发重新启动。`review --action retry` 仅包装原有 FAILED/BLOCKED 手工重试；UNCERTAIN 始终拒绝重放。

## WorkBuddy 半自动交接

`doctor` 显示 `workbuddy-manual=MANUAL_REQUIRED`。使用 `python tools/workbuddy_handoff.py prepare <独立交接目录> --identity <完整tuple.json> --prompt <提示词.txt> [--input <合成输入>]` 创建请求。按照生成的 `HANDOFF.md`，在已授权 WorkBuddy 客户端中完成人工任务并导出产物；`import <目录> --request-sha256 <实际请求哈希>` 只回收为 `REVIEW_REQUIRED`。`uncertain` 与 `reconcile` 保留人工操作记录，不启动模型、不伪造官方完成事件。

## 安全边界

本地 Python 测试和 CLI 模型都不等于 OS 沙箱。OS 隔离通过前仅使用合成或明确授权的非敏感输入；不要将真实项目根目录交给模型。此工具不修改系统账户、ACL、全局 MCP、客户端权限或登录状态。安装可见、进程启动、模型列表不代表真实任务成功；真实双 Agent 审查应查看独立原始运行证据。
