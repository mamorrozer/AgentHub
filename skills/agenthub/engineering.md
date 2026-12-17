C11 复用 submit 简报，headers、sources 可含待新建路径，context 中只读 .c 参与链接，regression 和 test 均在 tests/ 下。先确认可用 WSL GCC。independent=true 由豆包实施和自测，WB DeepSeek Flash 独立审查。C11 主机通过不等于硬件验收。用户已授权的本地检查可用 --gates 配置路径接入，先确认命令、输入和退出码约定可信。检查与输入不发 Worker。仅明确约定的断言失败可触发预算内返工，成功须匹配整行标记。自动分流 DIRECT 时本地自行执行检查。详见 docs/lean-submit.md。

submit 附录

修复可在原接口上复现的旧行为时，Python unittest 或 C++17 SINGLE 优先加 --prove-fix。自动分流 DIRECT 由当前模型本地验证，勿强制改派。Worker 写反例，控制器用相同新增测试重跑原实现。回执 fix_proof=ASSERTION_TO_PASS 表示原版触发断言且候选通过，仍要终审契约。C++ 使用 EV_ASSERT_*，或失败时输出 [FAIL] tests/文件.cpp:行号 expected 预期 并返回 1。不能用编译失败、崩溃、超时或新增接口缺失替代断言。测试无法区分时仅在原预算内返工，控制器冻结生产代码。SINGLE 仍由主模型终审。原生豆包两路共享，满时本地有界等待，无需盯进度。C++ 的 context 可指定只读 src/*.cpp。

Python 仅支持现有源文件和标准库 unittest，默认 SINGLE 或 DIRECT。必须独立审查的 Python 任务用显式受控流程，不能降低要求。C++17 的 --mode mixed --reference 本地目录 适合有参考实现的独立验收。无参考且需要判定固定顺序 JSON 断言可用 --mode mixed --reconcile，已有争议矩阵用 --resolve acceptance.cpp --reconcile。仅在明确允许两路 WB 和豆包时使用，分别上限 8 / 5 次。SINGLE 的 --external-verification 仅约束提示。省略 --wait 只启动控制器，不承诺唤醒客户端。

对照仅比较两个独立已完成、同起点同需求的 Codex 单轮会话。AH.cmd compare 直接线程 委派线程 --accepted-run run-编号 记录通过独立交叉验收的样本。未达标或终止的控制器用 --rejected-run，主模型接手用 --takeover-run，未完成的会话不计算额度。计数不是实际账单。

在项目根写 UTF-8 job.json，Windows 执行一次 AH.cmd job.json --limit 5，WSL 用 agenthub。默认豆包 DS Flash 实施与独立复核。只写需求和契约，验收细节交给独立 Worker。

    {"goal":"目标","leader_plan":{"strategy":"关键接口","risks":"约束","acceptance":"公开构建测试命令"},"harness":"native","workers":["doubao-dsflash"],"native_timeout":540,"max_repairs":1,"tasks":{"a.hpp":"实施","test.cpp":"测试"},"read_files":["a.hpp"],"check":["程序","参数"],"worker_acceptance":{"min_cases":10,"check":["wsl.exe","--","bash","-c","g++ -std=c++17 -DNDEBUG -Iinclude acceptance.cpp -o ac && ./ac"]}}

单头文件 C++17 功能需要独立矩阵时，优先精简 job.json，仅五键 {"preset":"cpp-header","goal":"契约","strategy":"主模型方案","header":"include/a.hpp","test":"tests/test_new.cpp"}。要求已有独立头文件和新测试路径，WSL g++，自动普通构建、UBSan 和至少 50 条隐藏用例。只需小改且本地可直接验证时优先直接做，避免委派成本超过实施。

worker_acceptance 用于可独立编译的 C++ 模块。按需调整命令，不手写矩阵，不把 acceptance.cpp 放入 tasks。其他语言去掉该字段。仅用可信检查命令。等待摘要，不盯日志，不重复开单。中断 --resume run-编号。只在重大歧义、方案变更、额度耗尽、无法解决或不可逆决策时上报。有 first_read 时先看生产差异及摘要，必要时查完整 review.patch 和 module-evidence.json，无 first_read 则查完整差异，在授权范围合入 candidate 并复测。长日志用 AH.cmd check 程序 参数。

自主巡检现有模块默认用 "harness":"native"、"inspect":true、"workers":["doubao-dsflash"]、"max_repairs":1，配 regression 和 --limit 5。只给范围、契约、公开命令、输出文件，勿提前指明缺陷。先确认原版全绿，随后独立 DS Flash 巡检会话只交付回归测试，旧版必须命中约定断言。如有独立兼容性用例，提供 compatibility_check 命令数组，按用例验证候选并用 exit_hints 返回脱敏故障类型，不只比较通过总数。另开 DS Flash 会话修复，冻结巡检测试，再次验证新旧版本并另开会话审查。NO_FINDING 表示未找到可证实问题，不代表模块无缺陷。仅返回一次摘要，终审优先看 review.patch，不能把阶段 Token 下降当成实际扣费降幅。

需要显式混用原生客户端时，native_roles 按 plan（巡检）、complex（修复）、review（独立审查）指定 worker，workers 也须包含相应 ID。wb-cn-native、wb-intl-native 是 WorkBuddy 本地 CLI，与 cn-deepseek、intl-deepseek 文本通道独立。两端尚未通过原生登录实测，不默认启用。仅在重新验证成功后分配工程任务。禁止绕过登录或借用其他客户端身份。

旧的文本输出路径可选 module=true。主模型定接口、反例和验收，工作模型负责实现与对应测试。提供 tasks、leader_plan、可信 check、private_inputs 和 repair_targets。旧文件必须标明 edit_ranges。每次最多两个输出，按依赖顺序传递实现，预留独立审查，累计两次截断终止。此模式尚未通过真实整单验收，不要扩大预算或反复派单。检查 module-evidence.json 和候选实际差异后再合入。大型模块先按接口拆小。

本地每批 1–12 个输出，默认总尝试 8 次，量力拆分，不自动加预算。已有文件默认精确替换，长文件用 edit_ranges 指定路径到起止行数组（从 1 开始，含两端），只回传所选段落。为可能失败的检查提供 repair_targets 和脱敏的验收约束。已有文件用 read_files 数组指定相对路径。已有测试同时列入 read_files 和 private_inputs，仅在本地检查，其他输入仅选允许外发的内容。check 在候选副本运行，只用可信命令，无系统隔离。若需受管授权，使用 managed=true 和 verify_cmd，禁止改道绕开授权。不要再启动高级模型规划。获准使用反重力时，简单后备用 Hydrogen，复杂后备用 Neon，只有明确需要的难题复核才用 Opus。

在项目根运行 AH.cmd 任务文件.json，等一次摘要。中断用 AH.cmd --resume run-编号。不要轮询、重复开单或把失败原日志灌回对话。遇到 PLAN_REQUIRED 自己补齐计划。对重大偏差重新判断方案。按摘要中的 folder 检查 candidate 目录，仅合入已核准的输出。在真实项目复测关键行为、反例和兼容性。工作模型复核仅作参考，最终结论由你给出，报告测试、未验证项和调用次数。

工程结项默认记录有效文件、问题与修复证据、独立测试、主模型用量、复现命令。已有本地提交时在项目根运行 AH.cmd meter 运行目录 --project-result 结项.json，结果保存在运行目录的 project-result.json。格式 {"base":"起点提交哈希","files":["有效变更路径"],"issues":{"问题":"修复证据或用 null 表示未修"},"tests":{"独立测试组":[通过数,总数]},"reproduce":"复现命令"}。无提交则手工记录，不为统计擅自提交。当前 Codex 轮次计数仅是截至采样时的观测，未知费用留空。

## 终审与本地应用

C++ 的 context 可包含不允许 Worker 修改的 src/*.cpp，原回归和新测试都链接这些源文件。--local-headers 只用于允许发送引用头文件的 C++ 项目。按相对目录、include、tests 查找双引号引用的 .hpp，最多自动补 12 个、共 48000 字节。可与 --explain 一起预览。未启用时只提供工单列出的文件。

回执包含 review_id 时可在原项目根执行 AH.cmd apply run-编号 预览，无写入。主模型先终审并选择可信验收命令。授权写入后，一次执行例如

    AH.cmd apply run-编号 --reviewed 回执review_id -- python -m unittest discover -s tests

验收命令必须覆盖本次变更并输出可计数的 unittest、pytest 或 CTest 摘要。默认超时 600 秒，可在 -- 前用 --timeout 秒数指定。只有 APPLIED 表示本次写入并通过。ALREADY_APPLIED 是历史结果，需要复测就单独 AH.cmd check。ROLLED_BACK 已回退本次写入。CONFLICT 必须核对用户改动。PENDING 表示中断，确保测试可安全重跑后再传同一命令。只回退候选文件，构建目录等命令副作用不在回退范围。绝不从 Worker 文本粘贴命令，不自动提交。没有 review_id 时保留手动终审与复测。

CMake 项目若根 CMakeLists.txt 内定义了 add_*_test(目标 源文件) 辅助函数，且已有旧回归同名注册，可在 submit 加 --ctest。先按需 --explain，控制器仅在本地生成与旧回归相邻的注册行。终审核对回执中的 ctest.insert，获准写入后用 apply，选择能重新配置、构建并输出新旧两个测试名的 CTest 命令。不要加 --quiet。未见两项明确通过会回退。该选项不把构建文件交给 Worker，不自动提交。DIRECT 时只提供注册建议。
