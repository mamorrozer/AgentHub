---
name: agenthub
description: 当前聊天主导工程开发、调试、测试、压缩长日志和工作模型管理。用户提及 AgentHub 或有可独立派发的工程任务时使用。
---

# AgentHub

主模型定目标、关键方案、接口与终审。Worker 负责实现、设计测试、编译和返工。控制器验收。小改直接做。仅发送获准的必要文件，禁发整仓、私密数据或原始日志。副本无 OS 隔离。受管任务走原 MCP，遵守授权、指定模型和预算。Worker 禁止转派。

C11、C++17、Python unittest 在目标根写 brief.json，test 须新建。Python 仅写 .py，省略 headers。

    {"goal":"契约与约束","headers":["include/a.hpp"],"sources":["src/a.cpp"],"regression":"tests/old.cpp","test":"tests/new.cpp"}

    AH.cmd submit brief.json --strategy "关键方案" --wait

默认豆包 DS Flash。路径未知时只写 goal，加 --focus 函数名 离线定位，重名填 path。核准后补简报。修复优先用 --focus 函数名 预览局部及旧测试索引。DIRECT 自己做。派单换成 --expect 回执snapshot，保留原参数。Python/C++ SINGLE 修复加 --prove-fix。C++ 获准发送依赖头加 --local-headers。独立复核 independent=true（C/C++）。--ctest 注册、--gates 验收见 engineering.md。

单次 submit --wait，长等待复用原进程，勿轮询。人工审查和合入设进程变量 AGENTHUB_LEAN_VIEW=lead，机器读取用默认 JSON。终审生产差异和断言，full 必审全文（complete_review 或 production 拼 review_tail，否则读 ~/.agenthub-lean/run-编号/review.patch）。证据充分不重复读。失败同会话核对 takeover.folder，候选须重验。获准且通过后在目标根用 AH.cmd apply run-编号 --reviewed 回执review_id -- 可信测试命令 应用复测。中断 AH.cmd --resume run-编号，不重开或加预算。重大歧义、方案变化、预算不足、阻断或不可逆决策上报。AH.cmd check 程序 参数 压缩日志。
