# AgentHub 效率与质量复测

本轮从 AgentHub 515c132 开始。视觉工程使用 edge-vision-rtsp-cpp 5026374 的录制材料，未改动该仓库。测试入口为 Python 3.12、Windows PowerShell 和 WSL。

## 在线 Python 工程对照

基线缺陷可用 `compact("1 failed in 0.1s\n3 passed in 0.2s", 0)` 复现。旧实现返回 EXIT_ZERO，未识别已报告的失败。两组使用相同的 brief.json、lean_check.py 和原有 test_lean_check.py，各自在独立目录和独立单轮 Codex 会话中完成。目标仅涉及多个 pytest 汇总段，不含 pytest 与 unittest 混跑。

| 整个单轮会话 | 主模型直接处理 | AgentHub 单 Worker |
| --- | ---: | ---: |
| 输入含缓存 | 136590 | 130891 |
| 未缓存输入 | 5485 | 5096 |
| 输出 | 1653 | 615 |
| 未缓存输入加输出 | 7138 | 5711 |
| 会话耗时（秒） | 57.172 | 105.501 |
| 外层交叉测试 | 24/24 | 24/24 |
| 独立组合 | 2000/2000 | 2000/2000 |

主会话未缓存输入加输出少 1427，降幅 19.99%。用时增加 48.329 秒。会话统计含各自规划、工具调用、验收及回答，两组自行执行的检查深度不同。直接组在自己的会话中额外做过组合验证。外层统一复测、控制器开发、准备副本和证据整理未纳入两组用量，不能将单样本差额解释为普遍因果收益或实际账单。compare.json 为两组原始汇总。

委派组真实使用一次豆包 DS Flash 原生 CLI，控制器耗时 76.16 秒，零返工。原回归 8 项，新增 10 项。worker.json 中 reviewed=false 表示 SINGLE 无第二个 Worker 复审，主会话进行了终验。原生 Worker 未报告用量，上游计费未知。已采用 Worker 的实现和新增测试，主模型没有重写候选。另一组的 6 项测试、差异与原始提交可重建交叉检查。使用下列命令在仓库根复测，需要 Git 历史中存在 515c132。

```powershell
.venv/Scripts/python.exe docs/evidence/lean-efficiency/cross.py
```

基线运行 24 项出现 18 条失败记录（含 subTest），两份修复均全绿。另用十种摘要的三段有序排列与两种退出状态检查状态及计数，每组 2000 种。已将本次比较登记到 py-one / SINGLE，与 C++ 隔离。当前单样本门槛为 25%，故相同范围建议 DIRECT。

## 离线复测

bench.json 的十组包含本地测试、模拟 Worker、真实编译及录制回答重放。没有重新派发十个在线任务。七组 Python unittest 覆盖日志、Python 接口、C 编译返工、CLI 子进程、逐例判定、路由与超时恢复。另三组为 Kotlin/JVM 参考控制（8 个公开、2420 个隐藏）、视觉工程控制器重放、视觉工程独立 19312 组算术检查。视觉工程历史矩阵的三条错误预期和一处人工注入缺陷均保留。复测工具不自动下载依赖，缺少编译器、子进程失败、零测试或跳过将使相应组无法通过。

在能实际编译的 GCC 环境执行。此机默认 D:/mingw64 的 cc1 缺少运行依赖，测试进程临时优先使用本机已有的可用工具链，未修改系统 PATH。Kotlin 编译器 classpath 组成见 ../issue-2/README.md。环境变量分别指向 Java 可执行文件、编译器 classpath、Kotlin 标准库。

```powershell
$env:PYTHONPATH = "$PWD/src"
.venv/Scripts/python.exe -m unittest discover -s tests -p "test_lean*.py"
.venv/Scripts/python.exe scripts/lean_bench.py --vision D:/Projects/edge-vision-rtsp-cpp --java $env:JAVA_EXE --compiler-cp $env:KOTLIN_COMPILER_CP --stdlib $env:KOTLIN_STDLIB --out bench-local.json
D:/AgentHub/AH.cmd stats --runs
D:/AgentHub/AH.cmd submit docs/evidence/lean-efficiency/brief.json --explain
```

## 调度决策

runs.json 是所有保留运行的快照，共 38 条，10 条 BLOCKED。路由、预算、截断和争议各 2 条，范围 1 条，其他 1 条。包含历史实验、不同版本和负对照，不能作为生产成功率。一次运行未提供尝试总数。路由健康使用另一个最近 24 小时窗口。观察到旧默认简单首选为 1/5，复杂首选为 2/6。相同角色的最近 32 条中排除中断和拒绝后满 5 次，有效成功不超过三分之一则降低默认顺位。已知工程检查失败也会扣分。重放证明顺序改变，没有证据证明替代通道在线更快。

--explain 的 shadow 只提示并发、接口和机械改名等不同处理建议，未接管实际调度。不能确定字节契约或第三次推导不支持任一原结论时，decisions.json 保留逐条 UNRESOLVED，整单停止。没有自动扩大预算、删除历史分支或启用外部推送。
