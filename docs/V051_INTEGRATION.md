# v0.5.1 个人预览集成版

只在独立目录安装，保留已有数据和原候选包。不同构建的任务、审批和验收记录不能互用。当前构建的验收以同一 ZIP 摘要对应的日志为准。许可证未决。

## 从草稿到结果

在项目页接入示例工程，在任务页创建草稿并校验。写入后复制登记命令，在对应安装目录的 Windows 终端执行。点击「跟踪此任务」会只读查询任务。来源、任务编号和账本状态一致时进入任务中心。未登记或读数不一致时可再次查询，页面不会替你批准或运行。

在任务详情核对命令、项目、范围、额度和时效。本人在真实终端确认后再按当前状态操作。完成后检查结果、历史和导出校验。重启后用同一数据目录核对任务。不要重放不确定的执行。

## Antigravity CLI

桌面程序和 agy 命令行程序分别发现。Windows 独立程序的默认位置是 %LOCALAPPDATA%\agy\bin\agy.exe。需要安装时查阅 [Google 官方说明](https://antigravity.google/docs/getting-started/?tab=sdk)。包内不分发该程序。

本构建的 Windows x64 版本固定为 1.5.29，SHA-256 为 1E6BC614F11310A6C6E9C6D643D3309F071D7D9F099E7E24C9007F0FEA59E88C。2026-12-12 核对了官方清单 SHA-512、Google LLC Authenticode 签名和版本输出。模型目录中的早期发现记录仍保留其原始日期与版本。

在安装目录运行 provider-setup.cmd doctor --json。installed 与 pin_ok 表示二进制发现及散列匹配，登录状态仍需验证。仅在核对来源和版本后使用交互式 pin-sync。不要把凭据写进工程。宿主信任、模型额度及单次调用按 [真实验证计划](V05_REAL_VALIDATION_PLAN.md) 单独确认。本地所有者模式没有文件或网络沙箱保证。生产隔离资格仍为 BLOCKED。

## 单次接入检查

在独立安装目录运行以下命令。每个模型使用单独的新目录。第二条可重复执行，只读检查计划、输入、宿主、策略、运行时、文件指纹和本地额度。退出码 2 表示仍有阻断项。PREFLIGHT_ONLY 仅表明静态检查通过，无法证明登录或远端额度。

~~~powershell
.\provider-setup.cmd verify-plan --provider antigravity-cli --model gemini-4-hydrogen-medium --work ..\agy-check --json
.\provider-setup.cmd verify-check --provider antigravity-cli --model gemini-4-hydrogen-medium --work ..\agy-check --json
~~~

Codex 使用 codex、gpt-6.1-sol 和独立的 ..\codex-check。先核实账户可用的模型和认证方式。两个计划默认均禁用。本人按真实验证计划分别审批后才能进入 verify-run。等待上限为 120 秒。看到 verification_attempt.json 后禁止重放，即使中断或未生成报告也应先对账。结果要求宿主启动记录、任务身份、实际模型、额度恰好扣一次、发布和复核散列全部匹配。输出必须为 OK，可带一个行尾换行。

### Antigravity 主力标准接入命令（无 Codex 环境）

无模型探针（`l01.runtime_probe`）已写入 `<data_root>/evidence/runtime/`（程序目录保持只读）。在本地交互式终端可直接使用正式子命令依次完成授权与检查：

~~~powershell
.\provider-setup.cmd trust init --profile local-owner --yes-ack LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX
.\provider-setup.cmd pin-sync --provider antigravity-cli
.\provider-setup.cmd probe --provider antigravity-cli --approved-by owner --json
.\provider-setup.cmd verify-plan --provider antigravity-cli --model gemini-4-hydrogen-medium --work ..\agy-check --json
.\provider-setup.cmd project-authorize --project ..\agy-check --provider antigravity-cli --model gemini-4-hydrogen-medium --grant-launches 1 --enable-verify-plan --json
.\provider-setup.cmd verify-check --provider antigravity-cli --model gemini-4-hydrogen-medium --work ..\agy-check --json
.\provider-setup.cmd verify-run --provider antigravity-cli --model gemini-4-hydrogen-medium --work ..\agy-check --confirm-live-budget --json
~~~

## 回归

在准备好离线依赖与浏览器缓存的 Windows Python 3.12 环境运行 scripts/run_acceptance_tests.py --work runtime/v051-check。使用新目录。该套件包含客户端集成和页面模拟测试。独立安装验收另用 scripts/accept_candidate.py。恢复验收会话后，执行成功的报告会清理旧的待审批提示。
