# R17 B06 · 独立执行监管原型

在 Windows 上，提交者只写 Engine 计划并取回句柄。独立的前台进程持有执行权。原型仅允许固定的 TEST_ONLY 合成工作，不能传命令、模型、文件路径或生产身份。没有注册服务、修改安装或替换公开的 Worker 执行入口。

> D04 已把放行点和启动证据换成可替换端口，并把真实 Host Broker 接到同一套监管器与账本上，见 `docs/R17_D04_RUNTIME_SUPERVISOR.md`。本文描述的夹具语义仍是默认端口，其测试与结论不变。

## 复跑

在源码根目录使用 Windows CPython 3.12。系统 Python 3.8.10 的 SQLite 缺少 json_extract，服务现在会在初始化之前拒绝。以下操作只用新的临时目录。

~~~powershell
$python = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
$env:AGENTHUB_DATA_ROOT_MODE = 'test'
Remove-Item Env:AGENTHUB_DATA_DIR -ErrorAction SilentlyContinue
$env:AGENTHUB_TEST_DATA_ROOT = Join-Path $env:TEMP ([guid]::NewGuid())
& $python -I -B engine/execution_supervisor.py submit demo --delay-ms 800
& $python -I -B engine/execution_supervisor.py once
& $python -I -B engine/execution_supervisor.py status demo
& $python -B -m unittest discover -s tests -p 'test_b06*.py' -v
~~~

使用 serve 代替 once 可持续扫描，Ctrl+C 停止。另一终端使用相同临时根环境变量，执行 submit second --mode tree --delay-ms 10000 --timeout-ms 15000，再执行 cancel second 和 status second。每条命令前都加上上面的 Python 与脚本路径。一个服务进程提供一个执行槽，多个服务可共用同一库。无人启动服务时不会自行执行，重启系统后需要由授权宿主重新启动。

## 状态与证据

- 每个请求对应一个单步骤计划。提交在 BEGIN IMMEDIATE 内一起注册不可变输入和 B06_TEST_ADMITTED 事件。同键同内容返回原句柄，异内容拒绝。扫描只选已登记的合成计划。测试根是受信任的本地夹具，不支持不受信任写入者。
- 沿用 plan_store 的 owner_token、lease_epoch、attempt_id、run_id 和预算。租约默认 3 秒，每四分之一周期续期。PENDING 在领取后、步骤开始前崩溃可由新代次领取。步骤开始后丢失租约由 B03 quarantine_expired 整代隔离，查询在扫描前也不会把过期执行显示为活跃。没有自动重试。
- 复用 Host 的 Windows API。固定 Python 引导进程在 stdin 等待，未放行前遇 EOF 退出。加入匿名 kill-on-close Job 后，记录 RESERVED、INTENT，锁内消费唯一 B06_GATE_CONSUMED 事件，绑定 PID 和创建时间。第二次锁内核对执行代次、取消意图，再写单字节。这个本地放行点与远端 RPC 不具备相同的事务保证。CONFIRMED 只代表本地放行成功，不能证明供应商计费或成功。
- 心跳证明监管者仍持权。进程句柄、退出码和 Job 活动数判断实际终止。查询按 PID 和创建时间重新观察根进程，访问失败保留 UNKNOWN。读者不凭 PID 杀进程。服务死亡会关闭 Job，查询不凭根进程消失推断整个树的业务结果。主机挂起、长时间数据库锁或时钟跳变可能延迟超时和恢复。
- 取消先写 B06_CANCEL_REQUESTED，重复提交幂等。放行前取消且确认未发送可释放预留。放行后需树清空再发布 CANCELLED 或 TIMEOUT，已观察到的正常退出优先。终态事件和步骤、计划一起提交。Engine 缺少这两种步骤状态，因此底层用 FAILED 加 error_code，接口以 B06_TERMINAL 细分。崩溃后取消意图保留，未证实的终态继续 UNCERTAIN。
- 丢失回执时保留预留或已扣数。人工结算使用原 reconcile_launch_budget，精确匹配 attempt 和 run，结算不等于接受结果。无签名事实时不从 NOT_RUN、PID 消失或超时推导退款。Worker 额度、日限额与计划预算独立，未模拟真实供应商结算。
- 旧 MCP 首次落盘失败拒绝启动。重读无本地所有者的 QUEUED/RUNNING 时，列表与详情均给 UNCERTAIN / WORKFLOW_OWNER_UNVERIFIED，原 JSON 不变。即使另一实例仍在执行也保守显示。内存写盘失败显示 WORKFLOW_STATE_WRITE_FAILED。旧 daemon 线程未迁移，存量记录不自动导入、取消或重放。

## B05 接入边界

基线 7ebfe40，已读 B01 9551a9f。B05 在 226f41b 时，git merge-tree 对 B03 与 B06 分别预演，二者均仅在 agenthub_workers/provider_cli.py 和 l01/bridge.py 有冲突。显式以 7ebfe40 为基线预演 B06 增量无冲突。由 B05 先整合 B01/B03 并保留双方授权与扣费逻辑，再按顺序摘取 c60d9e9 和 67e8406。文档单独提交。未改 B05 工作树。B06 不改 Router、L01、Broker、生产额度、安装和打包清单。

生产接线仍需 B05 实施以下步骤。

1. 在 B01 HostAttempt 可信查找和 Router 校验之后，将调用者、规范项目、稳定请求键、契约摘要、审批 epoch、绑定和输入快照绑定到原计划。完整治理保留 N02 attach_plan。只有全部匹配才允许入队。不能把测试环境变量或 ADMIT 事件当作生产授权。
2. 在真实宿主重新校验身份、租约、审批、取消和额度。用现有 ledger.acquire_launch 和 ProductionHostBroker.prepare/start 替换合成门闩，持久化原始 launch_id、各自的额度凭据和可验证收据。外部 RPC 不持有 SQLite 写锁。poll/cancel/reconcile 必须验签、核对代次和进程树，未知禁止重放。B01 同步 execute 不得同时消费同一请求。
3. Leader 只获得作用域内的提交、查询和取消入口。Task Center 只做投影。上线前补齐审批撤销、生产独立身份、跨库结算和重启验收。此原型不提供生产 API、OS 安全隔离或系统启动项。

## 2026-12-15 本地证据

Windows，Python 3.12.10，SQLite 3.49.1。用独立临时根、合成脚本、模拟回执。专项合计 42 项通过，无跳过。未跑全库或真实系统重启。

| 组 | 通过 | 验证内容 |
|---|---:|---|
| test_b06*.py | 13 | 双槽争抢、提交者退出、跨周期续租、拒绝旧代次、领取后退出、放行前取消、运行中取消、后代超时、退出码 17、崩溃窗口、人工结算、拒绝外来计划、MCP 投影 |
| test_b03*.py | 8 | 计划恢复、竞争与额度事务 |
| test_production_broker_reliability.py | 11 | 合成 Broker 回执和故障 |
| test_parallel_budget.py | 9 | 预算回归 |
| test_v053_mcp_ergonomics.py -k ah_workflow_run | 1 | 模拟 Worker 的正常异步流程。初次缺测试根在导入时拒绝，显式隔离后通过 |

强杀 serve 前独立读到子孙进程 ALIVE，强杀后分别验证原始进程身份不再存活。重开 serve 等待自然过期，得到 RECOVERY_REQUIRED、UNCERTAIN、used=1、取消意图保留。其他故障点通过 os._exit(71) 和测试库提前到期注入，INTENT、消费许可、放行未确认均保留 reserved=1。MCP 原探针 writer_exit=73，三个读数从 RUNNING / FAILED / RUNNING 变为 UNCERTAIN / UNCERTAIN / UNCERTAIN。
