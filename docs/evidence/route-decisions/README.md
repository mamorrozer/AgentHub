# 路由来源与真实验收

基线 9021433。目标是防止把手动选择当成路由成功，以及把没执行的测试算成通过。没有调整委派阈值，也没有增加模型调用。主模型仍负责技术判断与终审。

## 决策记录

submit 的离线说明与正式请求共用 route（自动建议）、selected（所选路径）、selection（auto 或 manual）、stage（目标验收阶段）及 shadow（仅建议）。快照绑定选择来源和建议，旧版预览需重新生成。stage 中 project_ctest 表示请求项目级 CTest 注册，成功合入仍以 apply 记录和独立复核为准。其他路径保守归类为 candidate。

AH.cmd stats --runs 的 decisions 汇总带明确来源、与原生执行模式相符的请求。可查看 controller_by_mode 对照执行情况。请求数量不能当成已启动、完成或验收通过数量。早期记录缺少来源，实际检查时 53 个运行目录均属 unclassified_runs。DIRECT 及离线预览不写目录，因此这项统计没有 DIRECT 的真实完成成本，也不能用来计算委派收益或总体占比。

[同起点预览](preview.json)取视觉仓库 f77120e 的 queue-push/brief.json（push、local-headers、ctest）和本仓库 41f7199 的 fix-proof/stability.json（compact）。使用空历史、prove-fix，分别选择 auto 与 single，每种执行两次。8 次输出按组一致，未创建任务，Worker 调用、失败、返工、超时各 0。视觉项目推荐 DIRECT，手动选 SINGLE。Python 推荐 SINGLE，手动选择相同时仍标为 manual。正式派单与预览的一致性另由隔离单测验证。

## 套件对照

在工作树根运行 `.venv/Scripts/python.exe -B docs/evidence/route-decisions/replay.py`。脚本从 Git 还原同一归档，读取前后两个脚本的真实命令，在不同临时副本上执行。详见[各组退出码、耗时、计数和日志摘要](results.json)。

| 离线套件 | 基线 | 修复后 |
| --- | --- | --- |
| 客户端集成 | 目录不存在，退出 1 | 131/131，9.38 秒 |
| Antigravity | 脚本不存在，退出 2 | 21/21，2.45 秒 |

首次调试副本漏带根模块 agenthub_data_root，AGY 20 项通过、1 项错误。补齐根模块后重新对照。没有执行客户端登录或真实上游调用。只对照验收路径及结果判定，未做全仓安装验收。执行时保留了已有的 snapshot_source 导入修正，独立回放不调用该函数。

Lean 396 项通过，验收脚本与发行检查 18 项通过。没有新增同题主模型完整开发会话，规划、执行、终审、合入分项 token 和真实订阅扣减均未知。前轮有中断和接管，见[完整记录](../lead-focus/README.md)。未合并不同阶段样本，未据此推算整单节省。
