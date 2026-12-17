# v0.6.1-preview 已知限制

- 本版是个人本地预览（开源发布候选，构建号见包内 VERSION.json），不是稳定版、正式 Release 或安全沙箱。Local 使用当前用户权限；Panel 默认只监听 `127.0.0.1`。
- **R15 历史初始化故障**：2026-12-15 在全新数据根上运行 `wizard.cmd`，apply 阶段 preflight 返回 `DATA_ROOT_INITIALIZATION_FAILED` / `E_VERSION_UNKNOWN`（`无法判定数据根版本`），向导退出码 1；此时 `data_root.meta.json` 已声明 `0.6.1-preview-candidate` / `v061-r15-785e6d8e`。后续 [Windows 验收](https://github.com/mamorrozer/AgentHub/actions/runs/50025343777) 的 wizard 已通过，该次测试仍有取消用例失败。各包以对应验收报告为准，不得手工创建纪元文件绕过。
- **许可证范围**：项目源码采用 MIT（根 `LICENSE`）。MIT 只覆盖本项目第一方代码；随包的 `cryptography` / `cffi` / `pycparser` 与 `playwright-core` 仍按各自许可证分发。第三方组件的权属与再分发条件尚未逐项完成外部审核，MIT 声明不代表这些审核已完成。
- **发布状态**：[RC3 已预发布](https://github.com/mamorrozer/AgentHub/releases/tag/v0.6.1-rc.3)。包内 MCP 自检及配置生成器仍使用旧路径，下载页提供独立自检脚本。
- **截图说明**：`docs/assets` 中两张 JPG 是 2026-12-07 针对 `v0.4.2-preview-candidate` 的历史界面截图（图中版本徽标仍是旧版本），只作版式参考，不代表当前界面或本次候选的验收结果；`agenthub-console-preview.svg` 是界面示意，不是运行截图。
- 在早期候选构建上已验证 Local 确定性任务（需求、测试、审查）与真实产物哈希；这些结论不自动适用于当前构建。任意代码生成不在已验证范围，能力检查会拒绝不支持的步骤。
- 在线 Worker 默认关闭，在线预算为 0，文件读取授权为空；真实在线 Worker 与真实 Windows VM 尚未验收。Token-Saver 为实验功能，未声明节省比例。
- L02/L03 使用合成 Guest、合成网页和 LocalBridge；它们不等于真实 VM 或生产浏览器。Browser 默认启用 DNS/回环防护，新增本地端口必须显式加入允许列表。
- `install-browser.cmd` 需要 Node.js 22，并从 Playwright 官方下载源获取 Chromium；离线机器需预先准备 Chromium 或设置可用的下载镜像。`playwright-core` 1.64.0 已随包，不需要 npm 安装。
- 默认安装不联网，并从随包 `wheels/` 安装固定的 `cryptography` / `cffi` / `pycparser` 依赖；若 doctor 报这些依赖缺失，应先复查离线安装完整性。`install.cmd --with-deps` 才会联网解析额外依赖。
- 首次向导只自动初始化全新的空数据根。已有数据但缺少 AF05 授权纪元时返回 `DATA_ROOT_MIGRATION_REQUIRED`，不会自动迁移；操作者需停止服务并按[Windows 数据根迁移步骤](INSTALL_AND_USAGE_zh.md#已有数据根迁移) inspect、preflight、检查快照计划、apply、verify。验证成功后向导才更新当前构建元数据。
- 每个最终候选的审批与执行状态只由该候选对应的真实 TTY 证据决定；缺少本次请求的人工审批及执行记录时，不得用历史测试或 UI 状态替代。
- 任务审批要求真实交互式 Windows 终端和逐字确认短语；每次审批绑定具体任务内容、身份和有效期。TTY 检查用于防止误触或管道审批，不构成 OS 沙箱，也不能抵御同一账户下有权运行任意程序的代码。
- 已授权的 Local 工作流限于本地支持的固定模板。启用配置不代表真实在线 Provider、生产 Worker 或 OS 隔离可用；这些能力不在本地 Preview 的验收范围内。
- F05 历史结果仍为 `overall=BLOCKED`，14 类阻断、17 个历史套件未验证；本预览不把它包装成全绿，也不要求所有历史测试通过。
- 最终安装实测使用官方 CPython 3.12.10；Node.js 22 与 Chromium 的完整矩阵仍需在干净机器上复核。
- 取消、恢复和高级 DAG 未完成完整矩阵验收。主流程测试范围见 [v0.4.2 最终验收报告](archive/FINAL_ACCEPTANCE_REPORT_v0.4.2.md)，该报告及其中的结论是当时构建的历史记录，不构成对当前 v0.6.1-preview 候选的验收。
- v0.4.0、v0.4.1、v0.4.2 的验收、发布说明与“全绿”表述都属于对应构建的历史记录；不得改写这些历史结果，也不得把它们当作当前候选已通过的依据。
