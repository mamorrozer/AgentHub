# 计数回绕修复与项目集成对照

## 工作范围

从视觉工程 d54f129 创建两个初始内容相同的工程副本，使用相同的 [工单](brief.json) 和同一份 [Release 全量命令](release.sh)。直接组由 Codex 完成代码、测试、注册、终审和复测。委派组由 Codex 确定策略并首次显式选择 SINGLE，控制器自动补齐引用头文件、冻结构建文件、编译运行新旧测试，检查改动行覆盖率。豆包 DS Flash 原生 CLI 一次完成代码和测试，无控制器返工。主模型批准后 apply 写入测试注册行，并在副本中重建，明确核对 test_stream_health 和 test_decoded 均通过。两组均完成 18/18，注册结果逐字节相同。

对照的两个单轮会话都包含工单阅读、实施或派单、终审与全项目 Release 验收。实验外层准备副本、编写独立判定器、对照结项、真实项目再次应用、消毒器回归和 AgentHub 开发不计入两组。与历史仅交候选的六组记录分开统计。工单未自动派单前缺同类历史，明确指定 SINGLE 以建立对照。

| [会话计数](compare.json) | 直接 | 委派 |
| --- | ---: | ---: |
| 含缓存输入 | 258555 | 194859 |
| 首轮未缓存输入 | 286 | 309 |
| 全部未缓存输入 | 9588 | 7282 |
| 输出 | 1694 | 885 |
| 未缓存输入加输出 | 11282 | 8167 |
| 主模型工具调用 | 9 | 7 |
| 秒数 | 111.033 | 206.225 |

本例指标少 27.61%，统一首轮未缓存输入至较高值后少 27.76%。委派多用 95.192 秒。Worker 用时 114.72 秒，局部验收 10.782 秒，副本集成复测 50 秒。回执按本机 o200k_base 计 560 token。未知实际扣量、国内 Worker 的总 token 和实际计费。单样本不代表跨任务平均收益。

## 质量与交付

原实现直接用 64 位无符号加法拼接 JSON，两个独立新测试在旧代码上编译成功并因断言失败。12,265 个固定样例和伪随机输入中有 6,029 个在旧版产生错误计数。极值在用例中刻意放大。两组结果均匹配 Python 任意精度整数，完整 JSON 字节、其他字段和顺序保持一致。新测试实际命中 Worker 修改的 12/12 个可测行。该接口只保证 JSON 数字文本精确，下游解析器仍需能表示超 64 位整数。

实际视觉项目采用 Worker 版本 f77120e。控制器联动更新 CMakeLists.txt、src/metrics.cpp、tests/test_decoded.cpp。在项目根独立重跑 Release 18/18。严格 ASan 和 UBSan 17/18，只有 test_onnx_detector 在 libonnxruntime.so.1 原有两处合计 512 字节泄漏。仅为这项使用既有例外后 18/18。详见 [验证记录](result.json)。未运行实机和在线流测试。

在 AgentHub 根的 WSL 环境运行。重放只需要本地视觉工程的 Git 历史、g++ 和 Python，无模型调用。全量项目检查需要原项目依赖与模型文件，检出 f77120e。

```bash
ev=/mnt/d/Projects/edge-vision-rtsp-cpp
scripts="$PWD/docs/evidence"
bash "$scripts/decoded/replay.sh" "$ev"
(cd "$ev" && bash "$scripts/decoded/release.sh" "$ev/third_party")
(cd "$ev" && bash "$scripts/rates/project.sh" sanitize)
(cd "$ev" && bash "$scripts/rates/project.sh" sanitize known-ort)
```
