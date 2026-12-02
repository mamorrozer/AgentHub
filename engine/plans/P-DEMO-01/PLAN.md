# PLAN — P-DEMO-01 巡检记录导出模块测试用例设计

plan_id: P-DEMO-01
plan_version: 1.2.0
plan_json: PLAN.json

> PLAN.json 是机器可读的唯一权威计划，本文件是目标、步骤与验收说明。
> 两文件通过 plan_version 与 PLAN.json 中的 plan_md_sha256 关联；任何一方改动都会使校验失败。

## 版本修订

- v1.0.0：首个计划，总预算 2，STEP-02 单步上限 1。
- v1.1.0：首次真实运行因模型信封格式错误失败后，显式修订单步上限为 2，总预算仍为 2；仅允许一次人工重试，不自动重试。
- v1.2.0：对齐 v0.2.5 客观验收规则（6–10 条、三类各至少 2 条、歧义集合精确匹配）；PLAN.md 不再记录动态预算消耗，实际用量只从 PLAN_RESULT / SQLite 读取。

## 目标

对一个**虚构**软件需求（巡检记录导出模块）完成三件事：

1. 由程序读取需求、校验输入哈希、抽取需求编号与已标注歧义；
2. 由低成本豆包 CLI 生成结构化测试用例，覆盖正常、边界与非法输入，并标注需求歧义；
3. 由程序校验用例编号、必要字段、需求追踪与覆盖情况，输出汇总报告。

全部数据为虚构文本，不涉及真实赛事平台、真实设备或隐藏缺陷实验。

## 步骤

### STEP-01 — 需求接收（L0，程序，零模型启动）

- 读取 `inputs/requirement.md`，复核 SHA-256 与 PLAN.json 声明一致。
- 抽取 `REQ-NN` 编号、需求文本与 `[AMBIGUITY]` 标注。
- 输出 `state/plans/P-DEMO-01/artifacts/STEP-01/requirements.json`。

### STEP-02 — 测试用例设计（L1，豆包 CLI，最多 2 次启动）

- 输入仅限 `inputs/requirement.md` 的副本，位于本步骤工作目录内。
- 模型为 `seed-lite-7b`，`effort=low`，最小权限 `ask_risky`。
- 输出一个 JSON 信封（8 个固定字段），`result` 含 `cases` 与 `ambiguities`。
- 用例要求：6–10 条；编号 `TC-001` 起连续且唯一；normal / boundary / invalid 三类各至少 2 条；每条用例至少 2 个有效步骤；每条需求至少被一条用例覆盖；每条显式歧义必须恰好声明一次。

### STEP-03 — 用例校验与汇总（L0，程序，零模型启动）

- 读取 STEP-02 的产物与 STEP-01 的需求摘要。
- 校验用例编号连续性、字段完整性、类别覆盖、需求追踪、未知需求编号、歧义声明。
- 输出 `validation_report.json`（含覆盖矩阵、缺口、逐项检查结果）。

## 验收要求

- 三个步骤必须由同一个 PLAN.json 读取，依赖关系为 STEP-01 → STEP-02 → STEP-03，STEP-03 同时依赖 STEP-01 与 STEP-02。
- STEP-01 与 STEP-03 不得消耗任何模型启动额度。
- 本轮计划总模型启动预算为 2；STEP-02 单步上限为 2；只允许一次显式人工重试，不自动重试，不切换更贵模型。实际启动次数只从 PLAN_RESULT / SQLite 读取，本文件不记录动态消耗。
- 结构通过只记为 `ARTIFACT_VALIDATED`；内容质量必须由独立审查者确认后才能记为 `ACCEPTED`。
- 若 STEP-02 结论为 UNCERTAIN、失败或被预算拒绝，STEP-03 必须被阻断，不得继续。

## 边界

- 不调用 AgentHub MCP，不 claim、不 submit、不生成 Gateway submission_id。
- 不使用付费 API，不调用 Codex，不启动远程后台服务，不接触真实设备。
- 模型输出只解析、校验和保存；不执行其中的命令，不据其创建文件，不允许其修改预算、权限或计划。
