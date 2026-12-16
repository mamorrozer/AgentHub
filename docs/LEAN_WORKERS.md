# R17 小任务分发

本机入口为 D:\AgentHub\AH-Lean.cmd。工作区主 Agent 负责确认目标、最小输入、独立输出路径和验收，用户只需要说目标。优先选择边界清楚的函数、测试、说明文件。跨模块重构和依赖链继续用原团队流程。一次启动等待结束，通常只读最后一行 JSON。只有 QUESTION 时向用户提出必要问题，BLOCKED 或 FAILED 时再看 attempts.json 和失败摘要。不要盲目重复提交。

在目标目录执行，以下命令会调用真实模型。

    D:\AgentHub\AH-Lean.cmd --goal "写一个纯 C11 函数 int signum(int x)，返回 -1、0、1，不写 main" --output sign.c --limit 4

修改已有文件要通过 --input sign.c 显式附上原文。其他输入也可重复指定。文本发给候选路由，仅提供获准外发的内容。需要测试时参照 scripts/lean-demo.json，由主 Agent 编写受信任务文件，执行 AH-Lean.cmd job.json --limit 7。inputs 是文件路径到文本的映射，outputs 是 1–4 个独立文件，tasks 可按路径指定要求以省掉规划，complex 列出复杂文件名，review 默认开启。没有自动遍历项目。输入与输出会保留在用户目录 .agenthub-lean 下的本次运行目录，candidate 中含输入副本，只取 outputs 指定文件。对照原项目做差异审查、应用并复测。

检查命令 check 为 argv，仅在临时副本中运行。临时目录没有 OS 隔离，程序拥有当前用户权限，勿执行不可信任务文件或未经评估的程序。失败时将至多 1200 字符诊断发回工作模型，整组最多返工一次。CHECK_EXIT_ZERO 只表示命令成功，还要核对断言数量与覆盖。CANDIDATE 表示未运行检查。复核排除已成功实施的路由，同一反代上游可能重合。

默认首选国内 hy4flash，第二个并行任务尝试国际 hy4flash-free。429 冷却 15 分钟，认证错误 30 分钟，普通故障 2 分钟。OpenCode 免费名放在最后，超时 20 秒。cheap_hours_hk 可设为香港时间小时整数列表，如 [12,13,20,21]，仅表示这些小时优先选国内 DeepSeek，不证明折扣。留空时 DeepSeek 可参与复核和故障接替。没有自动调用 Codex 或 Claude。若明确选择 AGY，可追加 --agy-model gemini-4-neon-low，规划、复杂实现或复核共最多一次启动。此项未做实际生成验证。

--limit 限制单次任务的本地尝试次数，含失败。它无法限制代理内部重试、上游积分、实际 token 或费用。本入口直接用本机文本接口及 CLI，与 R15 MCP 的租约、计量、恢复系统独立。不会自动覆盖源码、推送或发布。当前没有跨任务自动合并、生产隔离或费用保证。

## 本机验证 2026-12-16

第一次双文件 C 演练目录为 C:\Users\Song\.agenthub-lean\run-ktt8hmpu。5 次尝试，国际版限流后国内版接替，国内 DeepSeek 路由审查，GCC 通过。test.c 两条边界加 203 组双断言。此后调整了备用顺序、复核排除、数据库关闭和 CLI 参数。OpenCode 隔离运行出现模型缺失及超时。没有用此样本推算节省百分比或长期稳定性。
