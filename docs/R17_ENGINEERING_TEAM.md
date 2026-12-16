# R17 项目团队与目标交付

适用于 Windows 隔离测试宿主。已有 N02 Task 和 Engine Plan 负责审批、调度、预算与恢复。Python 角色是宿主已经审查并固定摘要的 TEST_ONLY 桩程序。示例没有调用真实模型，也不会写回用户项目。

## 一条命令体验

在独立工作树根目录，使用装好离线依赖的 CPython 3.12.10。保持输出文件名未占用。

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = "$pwd/src;$pwd"
python -B -m tests.team_demo "将limit重命名为capacity" --out "$env:TEMP/limit-delivery.zip"
python -B -m tests.team_demo "rename quota to allowance" --out "$env:TEMP/quota-delivery.zip"
```

示例建立一次性测试数据根，运行现有 async-serve，使用同一团队处理 Python 与 JSON 的命名变更。两条命令会得到不同的写入分工。演示退出时清理临时账本，仅保留导出的 ZIP。它不是通用 Python 重构工具，不承担跨作用域解析。未知目标、审查失败或范围冲突均不交付。

## 已配置宿主

在已启动 async-serve 且已注册项目的测试宿主中，CLI 和两个 MCP 使用相同 mcp_jobs。CLI 从宿主环境读取已配置的 AGENTHUB_N02_CONFIG、AGENTHUB_JOB_DATA_ROOT、AGENTHUB_JOB_ROLE 与会话身份，需要 queued、synthetic 和独立 test 根。不要将其指向真实数据根，不能用用户请求指定程序路径或注册表。

```powershell
python -m agenthub_orchestration.goal --project demo-project "将limit重命名为capacity" --out delivery.zip
python -m agenthub_orchestration.goal --project demo-project --resume $jobId --out recovered.zip
```

提交后标准错误立即提供 job_id。退出 0 表示校验和交付成功，1 表示拒绝、失败或未确认，2 表示观察期限结束，作业继续运行。可用 --wait 0 仅提交。--resume 只查询原任务，不重新启动。输出 ZIP 通过同一文件系统硬链接原子发布，不覆盖已有文件。manifest.json 记录原任务、各单元、审批和逐文件摘要，artifacts/review/ 下为候选和审查。领取时第二次读取产物并复算，发布前再次核对任务证据。若目标目录不支持硬链接则拒绝发布。

MCP 调用 ah_job_submit 或 agenthub_job_submit 的参数如下。

```json
{"job":{"project_id":"demo-project","goal":"将limit重命名为capacity"}}
```

## 团队契约

宿主在 N02 已注册项目条目上设置 synthetic_team。示例构造见 tests/test_engineering_team.py 的 setup_team 和 migration。

- manifest 为 E03 清单的绝对路径，sha256 固定其原始字节。项目与角色脚本位于一次性宿主工作区，项目位于数据根之外。清单与脚本不得位于项目或数据根内。角色脚本是可信宿主代码，拥有当前测试进程权限。源码哈希证明内容一致，不证明程序可信或 OS 隔离。禁止直接使用项目或模型给出的程序。
- roles 绑定 plan、left、right、review 到四个独立的 synthetic.* 提供方、服务和不同的实现脚本。E02 在启动前解析服务，E04 快照关联身份与尝试，N02 在启动前重新读取注册、输入文件及审批。常驻监督器观察到注册变更会阻断现有作业，新的配置需要重启该测试监督器后加载。
- inputs 明确列出 1–12 个批准的 UTF-8 文件。outputs 限定 2–12 个可创建或修改的相对路径。已有文件必须同时列入 inputs。output_policy 默认为 all，要求全部交付。subset 允许规划器依据目标选取子集，两个实施角色各自至少拥有一个写入路径且不可重叠。
- checks 将每个必验项目映射到独立期望值的 SHA-256。规范编码为 `json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")`。不要把验收器自报的 passed 作为预期值。

每个桩暴露 run(context)，只交换 JSON 数据。plan 返回 assignments，为 left 和 right 分配 objective 与 paths。两个实施进程独立收到自身分工和批准的原始文件，各自返回路径到完整新文本的映射。review 读取原始输入、计划和合并候选，独立计算每项 expected 与 actual。宿主要求项目集合完整，期望值匹配审批摘要，实际值与期望值规范编码完全一致。业务判断仍依赖受信审查程序，不能由这些检查推导生产资格。

## 回归与限制

`python -m unittest -v tests.test_engineering_team` 覆盖双 MCP、登记或脚本漂移、运行中撤销、错误业务结果、伪通过、跨项目、篡改和重复导出。单计划沿用 E05 的四次启动上限。失败后不自动增加预算或重放 UNCERTAIN。真实模型、生产端口、任意自然语言规划和自动合入不在此次验收范围。

## 交付与恢复

Engine 已记录确定终态、N02 仍显示 RUNNING 时，客户端仅在原等待期限内继续查询。退出码 2 和 PUBLICATION_UNCONFIRMED 表示发布尚未确认。对持久宿主可使用原 job_id 和 --resume 重新读取。执行本身为 UNCERTAIN 时仍需人工核对。一次性演示退出后临时账本即清除。

交付包包含批准输入的哈希和完整候选文件，可能包含未修改的内部文本。仅在获准的本地目录保存。复核时保留原始项目快照，核对 review.json 的 inputs、files 和 archive_sha256。包内哈希用于一致性检查，来源可信度需要从包外确认。
