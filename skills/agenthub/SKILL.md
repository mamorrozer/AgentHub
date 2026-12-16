---
name: agenthub
description: 当前聊天主导工程开发、调试、测试、压缩长日志和工作模型管理。用户提及 AgentHub 或有可独立派发的工程任务时使用。
---

# AgentHub

当前聊天做主模型，负责关键决策、接口、派单与终验。先看局部代码及约束，普通问答和极小操作直接处理。只对获准外发的本地任务使用临时副本（不是 OS 沙箱），不发整仓、私密数据和原始日志，不绕过受管授权、拒绝、指定模型或预算。受管任务走原 MCP。Worker 内禁止转派。

小改直接完成。有原回归、需要新测试的独立 C++17 模块，在工程根目录创建 brief.json，仅给契约、允许的文件和新测试名。主模型只定方案和终验。

    {"goal":"用户需求及接口","headers":["include/a.hpp"],"sources":["src/b.cpp"],"context":["include/types.hpp"],"regression":"tests/old.cpp","test":"tests/new.cpp"}

Windows 仅执行一次 D:/AgentHub/AH.cmd submit brief.json --strategy "关键方案" --wait。控制器根据本机同范围验收记录分流。DIRECT 自己完成，SINGLE 为豆包 DS Flash 实施自测和本机复测、主模型审查，TEAM 增加独立矩阵与审查。工具内部等待退出，只读一次终态，勿按间隔向模型汇报。省略 --wait 可后台提交，结果在 ~/.agenthub-lean/run-编号/delivery.json，不会自动唤醒聊天。明确要求独立验收加 independent=true。需要看分流时用 --explain，零调用。

有可信本地参考且时间优先的 C++ 独立验收可用 --mode mixed --reference 参考目录，WB 国内外 DeepSeek 做分析、测试和审查，豆包实施。无参考、固定顺序 JSON 字符串断言可用 --mode mixed --reconcile，已有争议矩阵用 --resolve acceptance.cpp --reconcile（旧回归必需）。两路盲算，只复核分歧，自动分开修测试和代码。新单最多各 8 / 5 次，不追加。其他无参考任务优先 TEAM。仅限已授权将局部上下文发给两种客户端的任务。SINGLE 只允许外部检查时可加 --external-verification，提示约束不等于禁用命令工具。

成功先读生产差异，有疑问再读完整证据。在授权范围内合入 candidate 复测。不要自动追加预算或重复开单。其他语言、巡检、恢复及高级用法按需读 engineering.md，管理资源先 AH.cmd workers list。仅同起点同目标且完成交叉验收的两个完整会话可用 AH.cmd compare 直接线程 委派线程 --accepted-run run-编号 校准，质量未达标改用 --rejected-run，中断对照不登记。长日志 AH.cmd check 程序 参数。
