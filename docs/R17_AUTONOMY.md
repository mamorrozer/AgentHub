# R17 目标规划、修复与跨进程恢复

本分支从 28f08dc 的团队执行与目标修复继续开发。所有执行证据限 Windows CPython 3.12.10 上的 SYNTHETIC / TEST_ONLY。角色是分开启动的本地确定性进程。没有验证真实模型、身份隔离或生产服务。

## 从一句话开始

在有离线依赖的 AgentHub 根目录中运行。请在独立 PowerShell 进程设置 PYTHONPATH，只提供受信的 AgentHub 路径。-P 避免把待分析仓库放入导入路径。--repo 指向你选择的源码目录，--out 必须是现有目录下的新 ZIP 文件。

```powershell
$python = (Resolve-Path .venv/Scripts/python.exe).Path
$env:PYTHONPATH = "$PWD;$PWD/src"
$env:PYTHONUTF8 = "1"
& $python -P -B -m agenthub_orchestration.repo_plan "分析 agy_quota.py 的缓存测试和依赖" --root .
& $python -P -B -m agenthub_orchestration.autonomy "修复 range_check.py 的边界错误" --repo D:/scratch/example --out D:/scratch/review.zip
```

示例仓库由两个 UTF-8 文件组成。

```python
# range_check.py
def inside(n):
    return n > 1 and n < 4
```

```python
# test_range_check.py
from range_check import inside
assert inside(0) == False
assert inside(1) == True
assert inside(2) == True
assert inside(3) == True
assert inside(4) == True
assert inside(5) == False
```

autonomy 返回 0 表示已导出且通过复核，2 表示仅规划，1 表示拒绝或运行失败。请先检查 manifest.json、artifacts/certify/review.json 和 changes.patch。candidate.zip 只含批准的输入集合，不能覆盖整个项目。工具不会应用补丁。此入口的账本位于临时目录，结束即清理。跨会话使用下文的持久宿主。

## 计划如何成为执行图

1. repo_plan 有界扫描目录，提取 Python 导入、命名、断言和分支。按强连通分量及依赖排序，标注影响范围、回归测试和复杂度。非 Python 文件只提供路径线索。计划可用于人工拆分，但不授予执行权限。
2. repo_execution 只编译能完整映射测试、独立且无扫描问题的 Python 模块。最多 12 个输入文件，每个 Python 输入最多 64 KiB。只读分析单文件上限 512 KiB。名称和意图用规则判断，中文自然语言歧义仍可能存在，建议明确写出文件名。未映射、跨模块或超范围测试会阻止自动修复。
3. 一个或两个 probe 进程按模块分工。每份测试独立解析，要求至少两个不同输入，每模块合计不超过 64 个用例。只接受受限的单函数返回表达式及简单断言。支持部分整数算术、比较、布尔、字符串方法和切片。不会导入项目或运行任意 pytest 代码。
4. replan 复查原始失败和初次候选，单处修改无法解决时接手两处修改搜索。所有相关测试必须同时通过，歧义或无解均拒绝。certify 用另一求值实现复算修复前后结果，检查策略、分工、修改范围及未变测试。搜索和复核共享语法定义，未证明未覆盖输入上的正确性。
5. E03 已登记团队有单独的失败处理。宿主可在 synthetic_team 中显式配置 `"review_rework":{"max_launches":4,"owners":{"constants":"left"}}`。仅对已结算且可复核的指定审查值不一致，依据该项配置创建至多一个关联任务。原任务保留 FAILED。复核两本账、文件和审批，沿用原时间上限。未授权、超时、进程状态未知或纠正再次失败均不自动重试。

## 持久执行与断线恢复

沿用 [E05 宿主](R17_E05_ASYNC_EXECUTION.md) 的隔离 test 数据根、N02 配置、LEADER 与 synthetic 模式。项目登记项可设 repository_planning 为 true，优先按仓库分析处理旧目标。需要长观察窗口时由宿主设置 synthetic_deadline_seconds，例如 14400，最大 86400。不会延长已批准任务或已到期授权。

```powershell
# 独立宿主进程
& $python -P -B -m engine.execution_supervisor async-serve --root $env:AGENTHUB_TEST_DATA_ROOT --n02-config $env:AGENTHUB_N02_CONFIG
# 已配置的 LEADER 客户端，先记录标准错误输出中的 job_id
& $python -P -B -m agenthub_orchestration.goal --project shop "修复计价测试失败" --wait 0
# 可在另一会话执行，替换为已记录的任务 ID
& $python -P -B -m agenthub_orchestration.goal --project shop --resume $jobId --wait 60 --out D:/scratch/resumed.zip
```

客户端等待超时不等于作业失败。--resume 观察原作业并跟随已关联的纠正任务，不发起新作业。宿主退出需要重启同一版本的 supervisor，使用相同配置和两本账。无需重投原目标。系统没有安装自启动服务。

恢复仅在无在途启动且已完成单元有一致证据时继续。核对计划摘要、许可、attempt、run、事实摘要、产物字节及预算。仅当终态证据已提交时可补记缺失的单元结果。终批发布也要核对审批和截止时间。冲突、失联中的启动或跨库发布缺口必须保持阻断或 UNCERTAIN，按既有 reconcile 流程检查，禁止重放。

## 离线复验

```powershell
& $python -B -m unittest -v tests.test_repo_plan tests.test_semantic_repair tests.test_repo_autonomy tests.test_autonomy_recovery tests.test_autonomy_cli tests.test_team_rework
& $python -B -u -m tests.autonomy_soak D:/scratch/new-soak --seconds 7200
```

长测使用全新外部目录，故意在首个单元提交后以 75 退出子进程。计时器关闭账本，真实等待，再启动新的宿主和客户端。总进程返回 0 且 verified.json 存在才可认定通过。检查 interrupted.json、result.zip、恢复事件和原任务 ID。模拟时钟的单测及短间隔演练应单列。
