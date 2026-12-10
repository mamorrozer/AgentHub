# AgentHub v0.4.2 缺陷闭环矩阵

The separate production Host branch has its own requirement/status matrix in
[PRODUCTION_HOST_TEST_REPORT.md](PRODUCTION_HOST_TEST_REPORT.md). Native key and
lifecycle primitives do not close missing production deployment/isolation.

## final8 最终交付核验

源码合成回归 PASS：492项，487通过、5项既有skip，0失败/错误；所有专项通过。独立安装、doctor、启停、备份恢复、隔离与持久性检查通过。**完整候选验收仍为 PARTIAL**：用户表示已审批，但本次对应账本为 RECEIVED、0审批、0执行；等待窗口结束后运行器已回滚并撤销纪元，不能证实final8完整执行/结果/历史/导出闭环。保留原始证据，不补写或迁移审批，不再要求用户输入命令。

final7曾有真实TTY成功审批和一次合成Worker成功执行，独立回读通过；它不替代final8。真实Gemini/Codex Worker仍BLOCKED：缺可信生产宿主、独立身份/OS隔离和生产KeyProvider证据；不得仅删安全闸启用。许可证UNRESOLVED_PENDING_OWNER_DECISION，publishable=false。附加断连测试被策略拒绝，保持NOT_RUN，不绕过。

final8 ZIP保持冻结，SHA-256为 `ec4304526607e2de5fa675b88cfaaead2bef4eca1d9f73e6b0a0fa2d12178c73`。本节是冻结后文档核验，不重建或替换ZIP；后文合成快照为对应测试阶段记录。当前完整结果见 CODEX_ACCEPTANCE_RESULTS.json（根目录文档使用docs/前缀）。原始验收位于runtime/accept-real-tty-final8/acceptance.json，后续核验位于runtime/final8-closeout/。

| 项目 | 实现与证据 | 状态 |
| --- | --- | --- |
| F-05 摘要误排除 | config.json夹具受保护；根摘要清单用相对排除，嵌套清单计入；test_ad02_digest_exclusions | SYNTHETIC_VERIFIED |
| F-06 仓库/发行语义 | .github仅repo-only；发行清单单列；test_final_packaging | SYNTHETIC_VERIFIED |
| 审批/执行一致性 | 真实TTY和OS身份；epoch marker透传；执行前状态门；test_final_core_safety | SYNTHETIC_VERIFIED |
| 备份/写回恢复 | 源/目标摘要、预备份manifest、损坏备份拒绝、部分恢复RECOVERY_REQUIRED；AF05系列 | SYNTHETIC_VERIFIED |
| Browser MCP生命周期/并发 | EOF清理、失败启动清理、共享启动promise、默认并发L03三轮 | SYNTHETIC_VERIFIED |
| 路径与HTTP边界 | 数据根重叠拒绝、scope检查、Host/session/CSRF、HTTP grant关闭 | SYNTHETIC_VERIFIED |
| Worker/预算 | 配额decision及释放、跨项目reservation分离、Codex终态/取消、pin拒绝缺失 | SYNTHETIC_VERIFIED |
| 安装后测试隔离 | final5安装反例已复现；新程序快照13/13+10/10+10/10且生产数据不变；新候选独立复验仍待执行 | SYNTHETIC_VERIFIED / INSTALL_PENDING |
| 真正人工业务闭环 | 新Windows TTY任务审批及回读 | NOT_RUN |
| Gemini/Codex真实Worker | 缺生产宿主KeyProvider、独立身份和隔离证据；账户未绕过 | BLOCKED |
| 正式许可证 | UNRESOLVED_PENDING_OWNER_DECISION，publishable=false | OWNER_DECISION_REQUIRED |

写回恢复验证覆盖进程异常，未证明断电持久性或任意中断整批事务；不宣称OS沙箱安全证明。


当前结果由 [CODEX_ACCEPTANCE_RESULTS.json](CODEX_ACCEPTANCE_RESULTS.json) 与 [CODEX_ACCEPTANCE_AND_TEST_REPORT.md](CODEX_ACCEPTANCE_AND_TEST_REPORT.md) 统一定义。源代码合成回归通过不代表独立安装、真实TTY或模型Worker通过。final3为历史基线；final4是客户端适配失败历史；final5源码回归通过但安装后测试隔离失败，候选已拒收。final7完整合成与安装自动化已通过；真实TTY执行及独立后续回读成功，但原harness事件名误断言导致FAIL。final8修复该验收器契约，独立安装和新审批以新报告为准，旧审批不迁移。

原文档逐字备份位于 `runtime/final-closure-20261209/original-documents/`；所有原始运行、失败日志和ZIP保留，历史数量不再作为当前结果。
