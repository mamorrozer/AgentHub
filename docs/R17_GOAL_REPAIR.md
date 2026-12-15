# R17 目标驱动的 Python 修复

在注册的 TEST_ONLY 项目中，将待测模块和 test_同名模块.py 放在 files 根目录。启动已有的隔离 synthetic 监督器，通过 ah_job_submit 或 agenthub_job_submit 传入下面的请求。

```json
{"job":{"project_id":"demo-project","goal":"修复失败的 Python 测试"}}
```

英文目标为 `fix failing Python tests`。默认幂等键会复用已有作业。修改源码或测试后需要新的键和审批。每个目标固定消耗最多四次本地进程启动，拒绝部分预算、替换计划、自定义约束和 OWNER_ONLINE。N02 记录文件摘要、运行器指纹和依赖，Engine 根据同一份计划调度。任务不会覆盖原文件。

## 三波执行

1. diagnose 和 propose 并行运行。前者逐个记录输入、期望和实际结果。后者搜索能满足全部样例的单运算符变更。
2. refine 比对前一步的失败集合，对没有单点解的模块追加一次双运算符搜索。多个同等代价的解、没有失败或仍未解决时拒绝交付。搜索限于每个文件最多八处运算符。不会调整测试或重放未知执行。
3. accept 用独立子进程和栈式求值器重新检查原始快照、修改范围及所有断言。候选生成使用递归求值。两者复用语法解析与宿主，无法证明样例之外的行为正确。

通过 job_status 查看各阶段，失败诊断位于对应单元的 orchestration.ext.repair_rejection。只有 job_verify 成功且 job_collect 返回 REHASHED 时才可领取。accept/candidate.zip 只包含参与测试的模块和原测试，accept/changes.patch 为相对于 files 的修改，accept/review.json 包含原始与最终断言、返工记录及散列。验收以审核过的输入快照为准。

在原始 files 的临时副本内检查补丁。Windows 上使用命令级参数保留混合换行，无需变更全局设置。应用后请核对 ZIP 与修补后的逐文件字节。

```powershell
git -c core.autocrlf=false apply --check $patch
git -c core.autocrlf=false apply $patch
```

## 支持范围和测试

- 1 到 6 对根目录模块与测试文件，遵循 N02 大小限制。仅处理 UTF-8 文件、单个普通函数、1 到 6 个位置参数和一条整数 return 表达式，支持加、减、乘、整除和取模。当前只提出运算符修改。
- 每个测试文件从对应模块导入函数，提供 2 到 64 个直接等式断言，至少两组不同输入。可放在无参 test_ 函数中。不会导入或运行用户模块。遇到不支持的断言直接拒收。目录外、嵌套包和其他命名约定未覆盖。
- 使用 CPython 3.12.10 运行 `python -m unittest -v tests.test_goal_repair`。仅测试代码会在字节严格等于固定夹具时执行原生 Python 复验。此流程使用本地模型无关的确定性修复器，不具备通用自然语言编程能力。
