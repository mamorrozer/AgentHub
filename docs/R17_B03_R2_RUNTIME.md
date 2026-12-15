# R17 B03-R2 · Controller 受控任务接口

本接口仅接收已登记、已审批、已迁移且具备历史表的 N02 L0 任务。模型启动上限必须为零，拒绝 handoff、workflow 和远程 Worker。没有新增服务、凭据或审批路径。B06 的固定 TEST_ONLY 队列有独立的计划格式，不导入 N02 计划。

## 宿主配置

由可信宿主启动 `python -m personal.controller.mcp_server`。使用既有数据根配置，并注入以下环境变量。缺失配置时拒绝调用。readonly profile 不开放这六个工具。

| 环境变量 | 含义 |
| --- | --- |
| AGENTHUB_N02_CONFIG | 可信 N02 JSON 配置绝对路径，绑定项目、账本、Python 和 Controller 目录 |
| AGENTHUB_JOB_CALLER | 宿主分配的稳定身份，每个安全主体使用独立的受保护进程和环境 |
| AGENTHUB_JOB_MODE | queued 只入账，local 入账后同步执行并返回状态 |

调用方不传身份、预算、审批、命令、路径或计划。宿主身份是本地信任边界，不提供远程认证，也不能防御可改写宿主环境或账本的主体。不要把同一 stdio 进程共享给不同权限的主体。MCP 不提供授权工具。

## MCP JSON-RPC

完成 initialize 和 notifications/initialized 后可从 tools/list 发现接口。示例每行一个请求。

~~~json
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"agenthub_job_submit","arguments":{"task_id":"N02-EXAMPLE"}}}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"agenthub_job_status","arguments":{"job_id":"N02-EXAMPLE"}}}
~~~

读取 result.structuredContent，检查 isError 和 ok。job_id 沿用账本内唯一的 task_id。提交断线后使用同一 ID 查询，重复提交拒绝。ok 表示操作受理，业务结论需看 state、execution 与 verified。

| 工具后缀 | 唯一参数 | 语义 |
| --- | --- | --- |
| submit | task_id | 审批、epoch、输入和零模型预算检查后，在 N02 同一事务登记唯一绑定及 job_submit 事件 |
| status | job_id | 读取 Task Center current_state.current.job，并返回 attempt_id、plan_id、controller_status、预算和取消意图 |
| collect | job_id | 仅 SUCCEEDED 且重新核验通过时返回 export 和 artifacts 的相对路径及摘要 |
| verify | job_id | 重新比对 N02 账本、清单和实际文件。后续篡改会拒绝，历史执行状态保留 |
| cancel | job_id | 排队时原子撤销，准备阶段在 launch intent 前再次检查。已有启动意图时只记录请求，不能凭 PID 或请求推断已停止 |
| reconcile | job_id | 只处理 UNCERTAIN，按绑定的 plan_id、指纹和租约代次检查 Engine，过期时隔离。返回 HELD，不退款、不重放、不验收产物 |

Task Center 的原始 current.state 保留 N02 语义。current.job.state 将已登记的 APPROVED 显示为 QUEUED，将排队撤销和有停止证据的启动前取消显示为 CANCELLED。执行超时为 UNCERTAIN / TIMEOUT_UNCERTAIN。若宿主崩溃后仍为 RUNNING，先通过既有本地 TTY task-reconcile 核实并关闭为 UNCERTAIN，MCP 不代签。Engine 和 N02 不共用提交事务，重复对账可重新读取已隔离的计划。没有进程停止证明时保留未决状态。

## 监管适配

queued 模式下，宿主可在另一进程使用相同配置、身份和已登记句柄调用以下接口。没有后台自动轮询。并发调用通过 N02 的 APPROVED → RUNNING 原子认领选出执行者。启动前重复核对审批和输入。状态查询不会触发执行。

~~~python
from contextlib import closing
from agenthub_orchestration.jobs import Runtime
from src.n02 import config, store

cfg = config.load(trusted_config_path)
with closing(store.open_store(cfg.ledger)) as ledger:
    result = Runtime(cfg, ledger, trusted_owner).run_once(job_id)
~~~

每次操作独占一个账本连接。跨进程调用通过 SQLite 协调。不可并行运行不识别 controller_jobs 的旧版本写入程序。回退前先停提交、核对队列和在途任务，保留账本和 Engine 工作区。

## 离线验证

使用 Python 3.12+ 在源码根执行。测试使用临时数据根、合成审批和本地 Engine。超时由 Controller 异常注入，另建过期 Engine 计划，未启动在线模型。

~~~powershell
$env:AGENTHUB_DATA_DIR = $null
$env:AGENTHUB_DATA_ROOT_MODE = "test"
$env:AGENTHUB_TEST_DATA_ROOT = Join-Path $env:TEMP ([guid]::NewGuid())
python -m unittest tests.test_b03_r2_runtime tests.test_b03_r2_rpc tests.test_b03_quota tests.test_b03_recovery tests.test_r17_b01_local tests.test_r17_b01_resources tests.test_r17_b01_runtime tests.test_parallel_budget tests.test_r17_orchestration_core
~~~
