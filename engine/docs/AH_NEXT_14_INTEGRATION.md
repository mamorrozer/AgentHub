# v0.3.2 集成边界

统一入口和独立项目模板见 QUICKSTART.md。默认只运行合成工程；Python -I 与目录分离不是 OS 沙箱。

## 架构

- PlanStore 管计划、租约、attempt、预算与审查；ledger 管进程执行及证据；Leader tasks/authority 管任务身份、单次授权和显式观察。未创建第三个调度器或统一迁移数据库。
- 真实启动的最终入口为 dispatch_authority.authorize_process_start。实际 argv client/model、Leader task、plan/step/run/attempt/session、prompt/plan SHA 必须与 canonical records 相符。私有 API 不是 OS 安全边界。
- leader.pipeline 委托同一 PlanRunner；旧 Leader.launch 不具有独立放行通道。
- CLI 审查由 PlanRunner accept/reject 校验实际产物后提交，再以 Leader.sync_plan_review 记录 canonical review 观察。跨库中断可显式重复 sync，不重放模型。
- 新 CLI artifact_sha256 是文件哈希，verification 另记 artifact_payload_sha256。旧 canonical hash 只在声明的 CLI step、精确 run 产物路径、正确 envelope task/run 身份下兼容；输出会标记 LEGACY_CANONICAL_JSON_SHA256。

## 本轮真实协作

原豆包用例通过哈希和 L0，独立 Codex 指出 TC-002 把空值与字段缺失混同。Leader 拒绝后，独立预算1/限次1的 seed-lite-7b/low 任务只返回 TC-002.preconditions；程序复用其余内容，独立复验接受。原证据保留，修改后的9用例与审查证据在 AH_NEXT_14 交付目录 final/。未执行导出产品本身，测试设计验收不代表产品通过。

test_case_revision/v1 是此试点的窄字段契约：只允许 TC-002 的 preconditions 与 change_summary；它不是任意文件修改权限。模型输出不会执行。常规软件工程整改模板是独立L0计划，预算0、最多一次；拒绝后的原计划 retry、整改子计划 retry 与嵌套整改均阻断。

OpenCodePlanAdapter 复用相同 PlanRunner/process evidence 契约，固定 opencode/mimo-v2.6-flash-free。本轮真实启动一次，返回 Free usage limit reached，预算已消耗、状态 UNCERTAIN，未自动重试或切换模型。配置和安装不证明实际任务成功。

WorkBuddy 官方 API 缺少已验证的模型与终结事件契约，保持 MANUAL_REQUIRED；可靠半自动文件交接见 AH_NEXT_14_WORKBUDDY_ISOLATION_TELEMETRY.md。手工导入结果只到 REVIEW_REQUIRED，不能冒充官方 API attestation。

## 性能与技术债

性能采集只读复用实际 launch/attempt-ended marker、ledger、PlanStore和review hash；不会把审查等候算作模型执行时间。USER_OBSERVED 与实测分开，未报告usage/cost则UNKNOWN，不按小样本自动更改路由。

已登记 P2：OpenCode 未持久化与 Doubao 同等的 run.json，进程重启后的 adapter run_detail/revalidate 恢复能力有限。PlanStore/ledger/原始stdout与supervisor证据仍持久化；UNCERTAIN只能显式对账，不自动重放。此限制不影响本轮额度失败的停止策略。

OS 隔离为 NOT_VERIFIED；隔离脚本只准备未执行，不能开放真实敏感项目根。reviewer 字符串是本地声明绑定，不是密码学身份认证；本轮独立来源由实际独立会话记录及其原始产物支持。
