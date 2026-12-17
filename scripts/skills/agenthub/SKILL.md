---
name: agenthub
description: 当前聊天主导工程开发、调试、测试、压缩长日志和工作模型管理。用户提及 AgentHub 或有可独立派发的工程任务时使用。
---

# AgentHub

当前聊天做主模型，负责关键决策、接口、派单与终验。先看局部代码及约束，普通问答和极小操作直接处理。只对获准外发的本地任务使用临时副本（不是 OS 沙箱），不发整仓、私密数据和原始日志，不绕过受管授权、拒绝、指定模型或预算。受管任务走原 MCP。Worker 内禁止转派。

小改直接完成。独立 C++17 模块涉及多个生产文件且有多项验收时，在工程根目录创建 brief.json，仅给契约、允许的文件和新测试名。主模型只定方案和终验。

    {"goal":"用户需求及接口","headers":["include/a.hpp"],"sources":["src/b.cpp"],"context":["include/types.hpp"],"regression":"tests/old.cpp","test":"tests/new.cpp"}

Windows 仅执行一次 `%AGENTHUB_HOME%\AH.cmd submit brief.json --strategy "关键方案" --wait`（将 `AGENTHUB_HOME` 配置为 AgentHub 安装目录）。独立控制器负责豆包 DS Flash 验收设计、实施、复测、审查和返工。工具内部等待退出，只读一次终态，勿按间隔向模型汇报。省略 --wait 可后台提交，结果在 ~/.agenthub-lean/run-编号/delivery.json，不会自动唤醒聊天。DIRECT 表示零启动，自己完成。明确要求独立验收才加 independent=true 覆盖小任务分流。

成功先读生产差异，有疑问再读完整证据。在授权范围内合入 candidate 复测。不要自动追加预算或重复开单。其他语言、巡检、恢复及高级用法按需读 engineering.md，管理资源先 AH.cmd workers list。长日志 AH.cmd check 程序 参数。
