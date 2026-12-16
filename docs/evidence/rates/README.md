# 两项视觉工程同题对照

AgentHub 基线为 f36d87e，视觉工程为 edge-vision-rtsp-cpp 的 5026374。两项都采用豆包候选。主模型给定关键契约，Worker 自行实现、编写测试、执行编译和测试。两项各调用一次豆包 CLI，无控制器返工。外层另做独立预期值、交叉复测、CMake 注册、README 和最终集成。单 Worker 未调用 WB 审查。两项都是供调用方使用的 API，尚未接入运行中的告警后台。

| 对照 | 直接组 | 委派组 | 观测变化 |
| --- | ---: | ---: | ---: |
| [窗口吞吐量](compare.json) 未缓存输入加输出 | 15099 | 22275 | 增加 47.53% |
| 主模型外层工具调用 | 9 | 12 | 增加 3 次 |
| 单轮秒数 | 96.439 | 190.182 | 增加 93.743 秒 |
| [告警防抖](../alarm/compare.json) 未缓存输入加输出 | 10170 | 4513 | 减少 55.62% |
| 主模型外层工具调用 | 6 | 4 | 减少 2 次 |
| 单轮秒数 | 78.532 | 203.059 | 增加 124.527 秒 |
| 两单合计 | 25269 | 26788 | 增加 6.01% |

每对使用相同源码、回归和 brief 的两个干净副本及两个独立 Codex 单轮会话。计数包含各自的规划、命令和派单、等待与终审。共同实验设计、外层复测与集成以及 AgentHub 自身开发未计入对照。外层工具调用按会话中的 function_call 和 custom_tool_call 条目计数，单次调用可封装多条命令。两组首轮未缓存输入分别是 212 对 9001、207 对 262。若单独把每对首轮输入统一到较高值，委派分别少 6.75% 和 55.86%。无法核实订阅扣量、Worker 总 token 或上游模型真实身份。

第一项由自动路由选 SINGLE。计入结果后，同类数值任务改为 DIRECT。第二项原先缺相似样本，显式指定 SINGLE 并启用 --local-headers。控制器补齐 types.hpp、metrics.hpp 和 test_common.hpp，src/metrics.cpp 仅链接，不允许改动。新终态回执直接给出经验证的生产差异和 review_id，委派组不再单独查补丁。第二单的回执按本机 o200k_base 编码为 746 token。训练样本加入后同类状态任务建议 SINGLE。任务、缓存与操作方式同时变化，无法把收益归因于其中单一改动。

两项均经 AH.cmd apply 检查候选、输入和两份补丁后写入，联动 Release 检查。在视觉工程 22c7fea，[吞吐量](result.json) 的独立 Python 整数预期覆盖 15972 组，旧测试和两份新测试都在两个实现通过。在 c3c3bcc，[告警](../alarm/result.json) 覆盖八种输入的全部六步序列，共 262144 条，两个实现也都通过原回归及两套测试。完整 Release 分别 15/15 和 16/16。严格 ASan 和 UBSan 分别 14/15 和 15/16，唯一失败是预编译 libonnxruntime.so.1 已知的两个 256 字节分配。按原项目方式仅对 test_onnx_detector 设置该库的 LSan 例外后分别 15/15 和 16/16。两项新测试在严格模式也通过。未进行摄像头、板卡或在线 RTSP 实测。

## 离线复测

在 WSL 的 AgentHub 根执行。replay.sh 从视觉工程 Git 取出各自基线和交付提交，用直接组补丁恢复另一组实现，并运行双方测试与独立判定器。不需要历史 Worker 目录或会话。项目全量构建需视觉工程原有第三方依赖。第二条至第四条命令在视觉项目当前检出版本执行，严格模式的已知泄漏应保留单独结果。

```bash
ev=/mnt/d/Projects/edge-vision-rtsp-cpp
scripts="$PWD/docs/evidence/rates"
bash "$scripts/replay.sh" "$ev"
(cd "$ev" && bash "$scripts/project.sh" release)
(cd "$ev" && bash "$scripts/project.sh" sanitize)
(cd "$ev" && bash "$scripts/project.sh" sanitize known-ort)
```

## 数据范围

`AH.cmd stats --routing` 的 paired 为历史全部有效单轮对照的实测总量，含失败记录时保留其成本。当前六组均验收通过，直接组 67198、委派组 48419，代理指标少 27.95%，累计用时 455.757 对 823.049 秒。两份缺失计数从视觉仓库 evidence/economy 的 peak 和 latency 原始对照恢复，逐一核验工单、候选散列、节省率与时间比，未新增样本。只有两组在执行前具备相似历史，按时间回放 15% 基础门槛的保守平均收益仍为负。样本存在选择偏差，不能解释为默认路由已经证明能节省 27.95%。订阅实扣依然未知。
