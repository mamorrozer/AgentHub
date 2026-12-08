# v0.4.2-preview 已知限制

- 本版是个人本地预览，不是稳定版或安全沙箱。Local 使用当前用户权限；Panel 默认只监听 `127.0.0.1`。
- 已验证 Local 确定性任务（需求、测试、审查）与真实产物哈希；任意代码生成不在已验证范围，能力检查会拒绝不支持的步骤。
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
- 取消、恢复和高级 DAG 未完成完整矩阵验收。已有主流程测试的范围见 [J05_FINAL_ACCEPTANCE_REPORT.md](J05_FINAL_ACCEPTANCE_REPORT.md)（历史 v0.1 记录）。
- 项目许可证及部分源码权属和分发条件尚待权利人确认，公开发布前须完成审核。
