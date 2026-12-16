---
name: agenthub
description: 当前聊天主导工程开发、调试、测试、压缩长日志和工作模型管理。用户提及 AgentHub 或有可独立派发的工程任务时使用。
---

# AgentHub

主模型负责理解目标、技术取舍、关键接口和终审。把模块实现、测试设计、编译和返工一起交给 Worker，本地控制器负责验收。先查局部事实，只问影响方案、验收或授权的问题。普通问答、极小改动直接做。仅向获准的 Worker 提供必要文件，禁发整仓、私密数据和原始日志。临时副本不提供 OS 隔离。受管任务走原 MCP，不绕过指定模型、预算、授权或拒绝。Worker 禁止转派。

已有回归的 C11、C++17 或 Python unittest 任务，在目标根写 brief.json。Python 不写 headers，路径换成 .py。test 必须是新文件。

    {"goal":"目标、契约、约束","headers":["include/a.hpp"],"sources":["src/a.cpp"],"regression":"tests/old.cpp","test":"tests/new.cpp"}

    D:/AgentHub/AH.cmd submit brief.json --strategy "关键方案" --wait

提交一次。支持通知就后台执行整条命令，保留 --wait，勿轮询。--explain 只看分流，DIRECT 自己做。委派默认豆包 DS Flash。独立复核加 independent=true（C/C++）。C++ 可在 context 指定只读 src/*.cpp，获准发送引用头文件时加 --local-headers。CMake 测试注册 --ctest、验收 --gates 和其他语言见 engineering.md。

终审回执生产差异，必要时读 ~/.agenthub-lean/run-编号/review.patch。授权写入且已通过终审时，在目标根用 AH.cmd apply run-编号 --reviewed 回执review_id -- 可信测试命令 应用并复测，详见 engineering.md。中断用 AH.cmd --resume run-编号，不重开单或加预算。只有重大歧义、方案变化、预算不足、无法解决或不可逆决策才上报。AH.cmd check 程序 参数 压缩长日志。AH.cmd stats --runs 查阻断。管理模型先 AH.cmd workers list。
