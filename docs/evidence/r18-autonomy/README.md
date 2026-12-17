# R18 第二批离线与实跑记录

2026-12-17，Windows，分支 r17/lean-workers，起点 53f2935。运行时代码截至 4766d63。按任务提交，未推送。生产源码净增 330 行，另有测试、评测工具和证据。未新增 CLI 开关。

## 决策

|状态|判断|
|---|---|
|已完成|路由和回放共用证据选择，区分冷启动、约束、质量回退、历史与实测。原生租约覆盖执行窗口。运行中断保留扣费。候选和验收材料绑定终审标识。|
|部分完成|Python 单文件顶层函数可局部编辑和按需读取。C11 可先咨询、独立复核及有界返工。已完成三套小工程的真实模型对照。|
|缺失|跨文件符号编辑、通用 Worker 主动咨询、原生第二执行器的工程交付、对称的逐单主模型用量、真实业务仓和硬件验收。Leader 接管保留分离记录，尚无通用的改后重新签发流程。|
|暂不采用|超时自动重发、用多数票替代审查、修改门槛、从旧记录猜测决策来源、为试验提高预算。|

|改动|预期收益与代价|验证与回退|
|---|---|---|
|7ab9ed1 路由|降低不完整样本误导决策的概率。可匹配数据减少|无效记录和冷启动专项测试。保留现有规则及 15% 基础线，需撤销时单独回退提交|
|06c1eb0 与 bae5645 调度|长任务不抢占同一通道。异常退出后容量最多继续占用到超时加 60 秒，至少 180 秒|合成时钟检查 899 秒和真实子进程退出。先清空在途任务再回退两个提交，勿删除账本|
|bae5645 与 4766d63 局部编辑和证据|减少源文件传输，查询占一轮。额外存储哈希。Advisor 占一轮，保留实施与复核名额|去掉可选 symbol、lookup 或 advisor 即恢复原输入。旧复核不能沿用到变化的候选。改动须重新核验|
|0363bba 评测|固定验收，增加编译和回放时间|独立命令，默认不派单。停用工具不影响生产路径|

## 12 题结果

三套合成工程分别为 C11 传感器、C++17 视觉计算和 Python 串口帧，均为主机测试。每题两组使用相同源码、头文件、公开测试和隐藏判据。每个基线都通过公开测试并以 22 退出隐藏测试，参考实现同时通过，合计 48 项符合预期。隐藏文件在本地由控制器使用，未随实施输入发送。目录分离不等于 OS 级盲测。

DIRECT 由单独的 Codex 子会话批量实现。委派组用 AH.cmd 在独立副本运行，4 道 C11 自动 TEAM，8 道手动 SINGLE，其中 4 道 C++ 自动建议 DIRECT，Python 建议 SINGLE。ADC 增加一次国内文本 Advisor。手动选择不计自动命中。两组有不同的实施提示和工具，不做因果节省推断。

|检查|DIRECT|委派|
|---|---:|---:|
|原公开回归|12/12|12/12|
|冻结隐藏验收|12/12|12/12|
|DIRECT 新测试|12/12|12/12|
|Worker 新测试|11/12|12/12|
|实验副本 apply 后重验|未使用 apply|12/12|

交叉回放保留失败。DIRECT 的 escape 对 bytearray 输入返回 bytearray，Worker 测试要求 bytes。冻结要求写明返回 bytes，但未明确可变输入，参考实现也使用 replace。不能据此改写原有 12 道隐藏判据成绩。下轮先冻结输入类型和反例再比较。每项交叉检查为一个套件，未把每个断言当成独立样本。

委派控制器耗时中位数 65.985 秒，范围 31.62–165.62 秒，不含 Leader 规划、终审或合入。DIRECT 单会话首尾约 103 秒，含批量开发。public_before.wall_seconds 只计脚本执行。两者计时范围不同。未达到 60 秒目标。

[逐题记录](pairs.json) 保留输入快照、路由、分阶段计时、调用、哈希、验收和合入复测。[双方代码](outputs.json) 可离线重放。[计量](metrics.json) 来自 DIRECT 独立会话的累计计数和 20 单的 attempts。DIRECT 未缓存输入 27,483，加输出 3,111，共 30,594。委派侧主模型同时参与产品开发，无法分离可比用量。29 条尝试包括 20 条豆包原生、7 条文本和 2 条 WB 原生鉴权阻断。仅文本返回输入 11,042、输出 13,171。null 表示未知。原生总用量、订阅扣减和节省率未知，未写入经济路由学习。未使用 Gemini。

离线 account.py 将 12 个主样本和 8 个额外试验逐单核对，共 15 次副本应用、4 次阻断、1 次失败。这些混合任务不用于计算工程成功率。重复题、遗漏运行、缺少复核标记、缺少复核材料、复测跳过、超预算、缺失用量填零、虚报节省八种反例均拒绝。

## 8 次额外试验

[额外记录](extra.json) 保留全部失败与接管。重复题及诊断不并入独立样本。

- run-ypf0znq9 在约 63 KB 文件仅发送 latency 片段和公开回归。首轮请求许可函数 ticks_to_us，第二轮交付。回执 repairs=1 代表查询占用轮次。旧版 3 项失败，新版 5 项通过，隐藏遍历 256 × 256 种输入。复测后哈希一致。
- run-kmrs6sm0 报警迟滞。首轮新增测试没识别特定中间温度的错误替代实现。控制器按预设 22 回发提示，第二轮只变更新测试，生产源码哈希相同，变异检查退出 0，国际文本 Reviewer 通过，合入复测通过。真实返工由控制器触发，Reviewer 给 FIX 再次复审的路径由合成测试覆盖。
- run-zauu3e24 首轮穷举温度码并识别变异，复审和合入通过。两次额外变异题均未向 Worker 提供变异源码。
- run-c63mn5p7 回绕用例中 10 与 65534 的差为 12，未达到 20。Worker 的测试误判，原单 FAILED。Leader 在新副本改为调用既有 age 并修正反例，旧版 3 项失败，新版 9 项通过。保留两套哈希，无自动交付收益。
- run-oj339y7c 缺末尾换行被拒。4766d63 后由控制器还原边界并重新解析。LF 和 CRLF 均已回归，未重派原单。
- run-o4glg7fy 的 WSL 包装器提前展开退出码，控制器拒收。新实验改用 wsl.exe --exec，在已知退出码 0、1、2 下分别得到 22、0、4 后才继续。
- run-5t0ca8u6 与 run-8cj164q6 分别在 WB 国内、国际原生鉴权受阻，各保留一次尝试。文本建议和复核不能证明第二个原生实现通道可用。

## 最终离线验收

[16 组检查及日志哈希](acceptance.json) 全部通过，另有安装夹具验证通过。隔离快照中本轮改动的 16 份 src 和 tests 文件与最终工作树逐字节一致。后加的 account.py 在工作树另验。Lean 专项 439/439，客户端 131/131，Antigravity 21/21。全仓 Python 1,833 项，直接通过 1,827 项。隔离快照缺少 Git 历史和本机 Codex 配置，跳过的文档、跨进程账本及不确定状态预算 6 项，在原工作树与独立数据目录下使用本机 CLI 发现配置补跑 6/6。未在这些离线检查中派单。

首轮检查后新增换行与诊断修正。中途一次执行因会话中断未产生总报告，保留在 accept-final。最终完整执行在本机 D:/AgentHub/dev/r18b-compare/accept-complete，退出码 0。doctor 的一项警告为隔离环境首次运行尚无 config.json。完整单元套件耗时 585.361 秒，接近 600 秒执行上限，后续宜拆分慢测并保留总数核对。

## 复现

在工作树根使用 PowerShell、Python 3.12 与 WSL GCC/G++。以下命令不会在线派单。cross.py 对已知分歧返回 1，应看到 escape direct 3/4 及总数 95/96。integrity.py 仅用于保留本机 15 份可信归档的环境，所有改写在临时副本进行。[负例](integrity.json) 包含 117 次拒绝和 15 次完整回滚。

```powershell
$env:PYTHONPATH="$PWD/src"
$env:PYTHONDONTWRITEBYTECODE="1"
$env:Path="D:\JetBrains\CLion 2025.3.3\bin\mingw\bin;"+$env:Path
$env:PLAYWRIGHT_BROWSERS_PATH="$env:LOCALAPPDATA/ms-playwright"
$py=".venv/Scripts/python.exe"
& $py -B tools/lean_trials/trial.py verify
& $py -B tools/lean_trials/cross.py docs/evidence/r18-autonomy
& $py -B tools/lean_trials/account.py docs/evidence/r18-autonomy
& $py -B tools/lean_trials/integrity.py docs/evidence/r18-autonomy
& $py -B -m unittest discover -s tests -t . -p "test_lean*.py"
& $py -B -X utf8 scripts/run_acceptance_tests.py --external-work --work "$env:TEMP/agenthub-$([guid]::NewGuid())"
```

单题可用 `python tools/lean_trials/trial.py alarm NEW_DIR` 生成新目录。在目录内先用 `AH.cmd submit brief.json --gates gates.json --focus hot` 预览。只有在授权和预算内才使用快照及策略正式执行。已计费原单不得用新编号重试。
