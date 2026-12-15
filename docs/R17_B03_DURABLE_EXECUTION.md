# R17 B03 · 可恢复的多 Agent 执行

基线为本地 r17/integration 6a506de。结论是复用 Engine 计划存储和宿主服务。Leader 只负责提交和读取，服务持有执行租约。此次交付包含内部修复和离线原型，未启用后台服务，未修改公共编排接口。

## 实验先于接线

| 实验 | 观察与处置 |
|---|---|
| tests/b03_mcp_probe.py | 调用真实 MCP 存储和查询函数写合成记录。写进程退出 73，新读者看到 RUNNING。注入写盘异常后进程内 FAILED，再换进程又是 RUNNING。此缺陷仍可复现。未启动模型或真实 MCP 会话。 |
| test_registration_rechecks_artifact_root_after_race | SQLite trace 在争用方 BEGIN 前让另一连接先提交。原实现通过 IntegrityError 分支返回不同产物根的计划。现在锁内检查完整契约，注册、旧字段回填和步骤写入一起提交。 |
| test_producer_exit_duplicate_submit_and_fresh_reader | 两个进程注册同一合成 spec 后立即退出。独立进程用 BoundedDagExecutor 和三方屏障并行运行三个 L0 步骤，后续进程执行数为 0。新读者校验固定路径及 SHA-256，改写第二份文件产生 MISMATCH。仅为临时目录测试，未验证 OS 隔离。 |
| test_crash_inside_recovery_then_two_reapers | 同一调度进程把三个步骤分别留在 RESERVED、INTENT、CONFIRMED 后 os._exit(71)。将临时库租约调至过去，恢复进程写完首个步骤即退出 72，重开库仍有 3 个 RUNNING。两进程再竞争，处理数量为 0 和 3。保留两笔预留及一笔实扣。逐笔模拟人工对账后 used=2，reserved=0，重复结算、旧写入、自动重跑都被拒绝。 |
| test_last_slot、test_heartbeat_and_epoch_change_defeat_stale_scan | 三进程竞争最后一份计划预算，仅一个成功。续期后及换代后，旧扫描结果均不能接管。 |
| test_b03_quota | 批量对账预期仅处理 ID 4，原实现处理了 1、2、3、4。原实现也会在桶计数为零时报告提交成功。修复后批量仅处理 UNCERTAIN，精确 ID 仍可处理未进入启动阶段的预留。桶更新未命中则事务回滚。三个进程对同一笔提交后强退，只留下 1 条 usage、1 次扣减。 |
| test_parallel_budget、test_v052_dogfood_p0_fixes | 启动后丢失轮询回执，原来预留从 1 变 0。日额度在 POLL_FAILED 和启动后产物被拒时也错误归零。取消抛错原来返回 TIMEOUT。现在未知启动和取消保留 UNCERTAIN，禁止自动清理，已知不计费的认证失败仍可退款。 |

## 权威与边界

| 事实 | 唯一写入方与现有能力 |
|---|---|
| 任务意图、审批 | src/n02/store.py 的 begin_execution、attach_plan、mark_uncertain。保留审批摘要和 epoch 校验。没有 N02 的轻量入口也必须经当前宿主授权。 |
| 调度、步骤、尝试 | engine/plan_store.py 的 plans、plan_steps、plan_events。plan_scheduler.py 能按 DAG 限并发和续约。plan_runner.py 检出孤儿后停止，原有 recover_stale_step 属于显式人工恢复。engine/_orphan_recovery.py 是独立、未接线的整代隔离原型。 |
| 单次外部执行 | engine/ledger.py 的 reserve 和 acquire_launch 提供运行指纹和单次启动权。plan_store 的 authorize_process_start 仅检查当前授权，不能单独作为一次性消费。agenthub_host/broker.py 的 prepare/start、ReplayJournal、进程树观察和签名结果提供宿主事实。重启后 reconcile 没有活动句柄时可返回 NOT_RUN，不能据此推断从未执行。 |
| 额度 | 计划 launch 上限、Worker 每尝试预算、personal/quota.py 调用额度、trust_policy 日限额是不同约束。沿用各自账本。一个请求绑定各自原始凭据，不把多个计数相加当作请求数。未上报 usage 保持 UNKNOWN。 |
| 展示和交付 | agenthub_task_center/unified_query.py 聚合 Controller、N02、交付记录。仅作投影。engine/durable/outbox.py 在自己的数据库内原子记录业务状态及通知，claim 有租约，消费者仍须去重。MCP JSON 和进程内缓存不拥有启动权。 |

## B01 接入顺序

1. 在可信入口解析 TaskContract，验证工作区、调用者、租约和权限。固定请求键由授权范围、规范项目 ID、Leader 提供的稳定请求 ID 构成。用它确定 plan_id，另存不可变契约摘要，包含输入内容、模型、预算、输出约束和工作区基线。同键同摘要返回原句柄，异摘要拒绝。断线后以原键查回，禁止用新随机 run_id 猜测重试。提交成功只在计划和可恢复输入均落盘、授权绑定可核验后返回。原型 spec 为固定夹具，真实输入快照与审批关联尚需实现。
2. 服务启动和周期扫描仅发现已获授权且绑定完整的计划，不能把所有 VALIDATED 计划当队列。N02 和 Engine 分库时，先注册计划、再 attach_plan，最后允许调度。中断时按同键补关联，未匹配或已撤销的任务不启动。Controller 和 Worker MCP 共用这个入口。Task Center 读旧状态不能替代写事务中的 fence。
3. 宿主服务以全新 owner_token 获取计划 epoch，按 step_id、attempt_id、run_id 绑定启动权和 quota request_key。先预留，再持久化 INTENT，再过宿主一次性许可。每次外发前重新检查授权及取消意图。SQLite 和外部处理器不共享事务。若启动后丢失确认，宁可挂起对账，也不再次外发。仅有供应商支持的幂等键或可信收据才能进一步消除歧义。
4. 调度续期应短于租约的三分之一。另由监督循环轮询每个 Broker handle，记录最近观察和硬截止时间。服务活着不证明子进程有进展。取消先在 plan_events 按 attempt 写意图，服务重启后继续投递给原宿主，确认树为空和终态后再发布 CANCELLED/TIMEOUT。禁止只凭 PID 终止。当前取消意图持久化和周期循环尚未接线。
5. 重启发现过期计划后，在新租约发放前调用 quarantine_expired，传扫描时 epoch。锁内复核有效期和代次，整批转 UNCERTAIN 并使旧写入失效。该函数不会杀进程、退款或重试。重查宿主 journal 和可验证结果。仅有确切未发出证据才能释放，已发生调用则幂等结算，证据冲突继续挂起。人工处理沿用 reconcile_launch_budget，必须匹配 attempt 和 run。对账不等于接受产物。时钟跳变可能导致保守隔离。
6. 工作目录按授权项目、计划、步骤和尝试隔离。以宿主固定的输入基线和允许路径为准，回收前校验受保护的结果清单、运行身份、文件类型和摘要，拒绝重解析路径和基线冲突。用现有交付事务复验并发布。低权限宿主不可用时保持阻断。合成哈希匹配不能证明来源可信。
7. 以 plan_events 的稳定事件 ID 与计划库身份派生 observation_id，扫描补投到现有 outbox，消费者按事件去重，投影按 epoch 和顺序拒绝回退。跨库采用可重放投影，不能假设两个 SQLite 文件共同提交。读取不启动、不退款、不隐式恢复。旧 MCP 工作流仅作历史记录，老 RUNNING 缺乏绑定时显示待核实，不自动导入执行。
8. B01 当前 lifecycle.py 的 start 目标不包含 UNCERTAIN，PREPARED 也不能直接转 UNCERTAIN。需要先约定启动回执未知的表达，再接入 Router。不得把未知映射为可重试 FAILED。迁移以单入口开关切换写入方，禁止新旧调度器双写。回退先停新提交并保留在途句柄，未结算任务继续隔离。

## 限制和验证

现有人工批量对账仍信任操作员提供的 evidence，不能由模型自动生成。日额度退款标志依赖进程内 debit，跨进程退款前仍需在原日额度记录内绑定持久 debit ID。WorkerAdapter 对部分 BrokerError 的本地启动预算处理也需与签名未启动证据统一。此分支宁可对未确认启动保留预留，可能增加人工核对量。没有做全链路恰好一次、真实重启、真实模型计费或独立 Windows 身份验收。

在仓库根使用具备项目依赖的 Python，按下列 PowerShell 片段复跑。每组使用独立临时 TEST_DATA_ROOT，勿设置真实数据目录。MCP 探针单独报告反例。

```powershell
$env:AGENTHUB_DATA_ROOT_MODE='test'
Remove-Item Env:AGENTHUB_DATA_DIR -ErrorAction SilentlyContinue
$py='python'
foreach($name in 'b03*','parallel_budget','production_broker_reliability','h09_integration','r17_orchestration_core','v141_durability','v052_dogfood_p0_fixes','j02_core_fixes'){
    $env:AGENTHUB_TEST_DATA_ROOT=Join-Path $env:TEMP ([guid]::NewGuid())
    $filter=@()
    if($name -eq 'v052_dogfood_p0_fixes'){$filter=@('-k','timeout_override')}
    if($name -eq 'j02_core_fixes'){$filter=@('-k','ArtifactTransactionRegressionTests')}
    Write-Output $name
    & $py -B -m unittest discover -s tests -p "test_$name.py" @filter
    if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}
}
& $py -B tests/b03_mcp_probe.py
```

本机 2026-12-15 共发现 62 项，61 通过，1 跳过，0 失败。跳过项为 v141 的子进程额度测试，缺 AGENTHUB_CODEX_EXE。上述八组分别为 8、9、11、5、20、3、1、5 项。Broker 使用 FakeControl 和合成签名。探针输出为 {"writer_exit": 73, "fresh": "RUNNING", "memory": "FAILED", "restart": "RUNNING"}。只运行列出的专项，未跑全库。
