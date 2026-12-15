# R17 IC01 统一执行与本地验收

## 从目标到交付

在已注册的测试项目 files 目录放入 main.py 和 lib/tool.py。仅在隔离的 synthetic 宿主上，用 Leader 通过 ah_job_submit 或 agenthub_job_submit 发送下列 JSON。

```json
{"job":{"project_id":"demo-project","goal":"打包并校验 Python 源码：main.py，lib/tool.py"}}
```

英文形式为 `package Python sources: main.py,lib/tool.py`。这条确定性规则只处理显式列出的源码，最多 12 个文件，每个 1 到 65536 字节，总计不超过 262144 字节。未知目标须另交显式 units。固定目标拒绝额外约束或改写执行图，沿用 N02 的文件作用域和内容审批。默认幂等键复用相同请求，变更输入后请使用新键。审批和预算须覆盖三个启动。

使用现有 async-once 或 async-serve 消费计划。第一波并行生成固定顺序和时间戳的 sources.zip 与逐文件编译和摘要清单 manifest.json。第二波在独立子进程中读取这两份产物和自身的已批快照，比较成员、顺序、原始字节、摘要并重新编译，产出 acceptance.json。编译不会执行源码。此处独立性限于隔离进程和重新计算，三者共享宿主与脚本信任根。结果只覆盖清单内源码的一致性与可编译性，未执行业务测试或评估需求正确性。

用返回的 job_id 调用任一入口的 job_status、job_verify、job_collect。仅在 COMPLETED 且重新核验通过时领取。本地复现命令为 `python -m unittest -v tests.test_ic01_package_goal tests.test_e05_async_execution tests.test_a12_cross_layer_acceptance`，使用 CPython 3.12.10、离线锁定依赖与独立测试数据根。

## 决策与持久化

- E06 提供发现描述。E02 依据资源类型与服务能力选择、解析，模型通道无文件编辑权。E03 合成资源受独立宿主和密封清单约束。真实授权、预算和费用审批不会由发现结果产生。
- N02 Task 记录请求、项目身份、审批、结果和归属，Engine Plan 保存步骤、事件和启动证据。两个 MCP 共享 AsyncJobService。每波重新检查快照、有效期、审批与取消意图，再经 WorkerExecutor 与本地测试 Broker 启动。同步入口与异步入口保留各自生命周期。
- E04 区分观测来源。D02/L01 继续处理费用、启动事实和幂等退款。进程启动不能证明请求已发送，未观测费用保持 UNKNOWN。生产异步通道关闭。
- disconnect 只解除会话。跨账本写入中断或丢失启动事实时先查状态再 reconcile。UNCERTAIN 禁止自动重放与 rework。收集端校验任务、计划、完整结果字节和逐件产物。独立证据缺失时保留阻断。
