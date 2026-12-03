# v0.2.0-preview 已知限制

- 本版是个人本地预览，不是稳定版或安全沙箱。Local 使用当前用户权限；Panel 默认只监听 `127.0.0.1`。
- 已验证 Local 确定性任务（需求、测试、审查）与真实产物哈希；任意代码生成不在已验证范围，能力检查会拒绝不支持的步骤。
- 在线 Worker 默认关闭，在线预算为 0，文件读取授权为空；真实在线 Worker 与真实 Windows VM 尚未验收。Token-Saver 为实验功能，未声明节省比例。
- L02/L03 使用合成 Guest、合成网页和 LocalBridge；它们不等于真实 VM 或生产浏览器。Browser 默认启用 DNS/回环防护，新增本地端口必须显式加入允许列表。
- `install-browser.cmd` 需要 Node.js 22，并从 Playwright 官方下载源获取 Chromium；离线机器需预先准备 Chromium 或设置可用的下载镜像。`playwright-core` 1.64.0 已随包，不需要 npm 安装。
- 默认安装不联网；`doctor.cmd` 可能报告 `cryptography` / `cffi` / `pycparser` 缺失。需要引擎签名时运行 `install.cmd --with-deps`。
- F05 历史结果仍为 `overall=BLOCKED`，14 类阻断、17 个历史套件未验证；本预览不把它包装成全绿，也不要求所有历史测试通过。
- 最终安装实测使用官方 CPython 3.12.10；Node.js 22 与 Chromium 的完整矩阵仍需在干净机器上复核。
- 取消、恢复和高级 DAG 未完成完整矩阵验收。已有主流程测试的范围见 [J05_FINAL_ACCEPTANCE_REPORT.md](J05_FINAL_ACCEPTANCE_REPORT.md)（历史 v0.1 记录）。
- 项目许可证及部分源码权属和分发条件尚待权利人确认，公开发布前须完成审核。
