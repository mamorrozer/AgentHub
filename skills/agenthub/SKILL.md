---
name: agenthub
description: 当前聊天主导工程开发、调试、测试、压缩长日志和工作模型管理。用户提及 AgentHub 或有可独立派发的工程任务时使用。
---

# AgentHub

当前聊天做主模型，负责关键决策、接口、派单与终验。先看局部代码及约束，普通问答和极小操作直接处理。只对获准外发的本地任务使用临时副本（不是 OS 沙箱），不发整仓、私密数据和原始日志，不绕过受管授权、拒绝、指定模型或预算。受管任务走原 MCP。Worker 内禁止转派。

在项目根写 UTF-8 job.json，Windows 执行一次 D:/AgentHub/AH.cmd job.json --limit 5，WSL 用 agenthub。默认豆包 DS Flash 实施与独立复核。只写需求和契约，验收细节交给独立 Worker。

    {"goal":"目标","leader_plan":{"strategy":"关键接口","risks":"约束","acceptance":"公开构建测试命令"},"harness":"native","workers":["doubao-dsflash"],"native_timeout":540,"max_repairs":1,"tasks":{"a.hpp":"实施","test.cpp":"测试"},"read_files":["a.hpp"],"check":["程序","参数"],"worker_acceptance":{"min_cases":10,"check":["wsl.exe","--","bash","-c","g++ -std=c++17 -DNDEBUG -Iinclude acceptance.cpp -o ac && ./ac"]}}

单头文件 C++17 功能需要独立矩阵时，优先精简 job.json，仅五键 {"preset":"cpp-header","goal":"契约","strategy":"主模型方案","header":"include/a.hpp","test":"tests/test_new.cpp"}。要求已有独立头文件和新测试路径，WSL g++，自动普通构建、UBSan 和至少 50 条隐藏用例。只需小改且本地可直接验证时优先直接做，避免委派成本超过实施。

worker_acceptance 用于可独立编译的 C++ 模块。按需调整命令，不手写矩阵，不把 acceptance.cpp 放入 tasks。其他语言去掉该字段。仅用可信检查命令。等待摘要，不盯日志，不重复开单。中断 --resume run-编号。只在重大歧义、方案变更、额度耗尽、无法解决或不可逆决策时上报。有 first_read 时先看生产差异及摘要，必要时查完整 review.patch 和 module-evidence.json，无 first_read 则查完整差异，在授权范围合入 candidate 并复测。长日志用 AH.cmd check 程序 参数。

巡检、回归、非原生路径和工程结项按需读 engineering.md。管理资源先 AH.cmd workers list，再看 workers.md。完整对照用 AH.cmd compare 直接组线程ID 委派组线程ID，限两个已结束的独立单轮 Codex 会话。计数不等于实际扣费。
