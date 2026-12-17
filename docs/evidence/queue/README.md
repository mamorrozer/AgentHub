# 队列一致性与新增测试有效性

## 真实工程结果

视觉工程基线 c3c3bcc，交付 d54f129。VisionPipeline::metrics 过去分别读取入队数和淘汰数。容量为 7 的队列写入 7 次，先读入队数，再写一次，再读淘汰数，会得到 7 和 1，此时这对值从未在队列中同时出现。[独立程序](oracle.cpp) 在旧代码复现了这个交错。这个实验主动控制了读取顺序，未统计线上故障率。

[工单](brief.json) 使用 --local-headers，由自动路由选择 SINGLE。豆包 DS Flash 原生 CLI 在 run-9zyczpad 一次提交公开的 Snapshot、snapshot() 和 423 行测试，控制器零返工。真实服务的实际模型和账单未独立确认。主模型复核了差异、接入管线的两个取数点并注册 CTest。接口返回同一把锁内的值副本，未把整个管线或两个队列变成跨模块原子快照。

[控制器记录](result.json) 显示 82.05 秒 Worker、7.828 秒局部检查，含 3.141 秒覆盖率复测。终态回执按本机 o200k_base 计数为 474 token，包含完整生产差异。该单未跑直做组，不纳入节省率。通过 apply 后 Release 17/17，严格 ASan 和 UBSan 16/17。唯一失败项是 test_onnx_detector，预编译 libonnxruntime.so.1 两处各 256 字节泄漏。仅对这一项使用原项目已有例外后 17/17。额外的 ASan 和 UBSan 压力测试用四个写线程、三个读线程，三轮各 100000 次写入通过。没有运行 TSan、实机或长时浸泡。

## 离线检查

[受控测试变异](mutation.py) 对三个功能各引入五种具体行为错误。三个原始 Worker 测试都通过。15 个变体全部编译成功，均由对应 Worker 测试的显式失败断言终止。该脚本限定这三个模块并在临时副本运行。它没有作为每单标配，不会静默改动项目，也不能据此推断所有错误都可被识别。

[回放](check_relevance.py) 从 Git 提取三个功能各自的原版与交付版。只用新测试执行覆盖率探针，再将测试临时替换为空 main。队列的模板类在空测试中未实例化，最初重放得到 NO_LINES。控制器现在区分有运行记录的空入口和纯编译期检查。[实际计数](coverage.json) 只描述 gcov 可映射的变动行，不能证明断言充分。工作模型收到的反馈限于允许修改的测试、局部行位置与修复目标。测试修复闭环使用合成编辑器和真实 WSL 编译器验证，线上三个任务都首次通过，没有触发真实返工。

在 Windows 的 AgentHub 根运行

```powershell
.venv/Scripts/python.exe -B docs/evidence/queue/check_relevance.py D:/Projects/edge-vision-rtsp-cpp
```

在 WSL 的 AgentHub 根运行，视觉仓库检出 d54f129，保留原项目第三方依赖

```bash
ev=/mnt/d/Projects/edge-vision-rtsp-cpp
scripts="$PWD/docs/evidence"
(cd "$ev" && bash "$scripts/queue/verify.sh")
(cd "$ev" && python3 "$scripts/queue/mutation.py")
(cd "$ev" && bash "$scripts/rates/project.sh" release)
(cd "$ev" && bash "$scripts/rates/project.sh" sanitize)
(cd "$ev" && bash "$scripts/rates/project.sh" sanitize known-ort)
```
