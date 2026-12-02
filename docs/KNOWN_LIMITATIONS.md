# v0.1.0-preview 已知限制

- 本版是个人本地预览，不是稳定版或安全沙箱。Local 使用当前用户权限；Panel 默认只监听本机。
- 已验证 Local `requirements` 确定性任务和产物校验；任意代码生成不在已验证范围。`implement` 步骤可能返回 `CAPABILITY_MISSING`。
- 在线 Worker 默认关闭，在线预算为 0；最新版真实在线 Worker 尚未验收。Token-Saver 为实验功能，未声明节省比例。排除的 `client_integration/vendor/task27_src` 会影响依赖它的外部 Worker。
- F05 `overall=BLOCKED`，14 类 BLOCKED，17 个历史套件未验证；本次按调整后的个人预览标准不将其作为共同阻断项，结果没有改为通过。
- 最终候选的独立安装在中文及空格路径使用官方 CPython 3.12.10 验证，不能据此宣称干净虚拟机或其他操作系统通过。3.13 为安装器支持系列，具体历史验证见安装报告。
- 默认离线安装时可选依赖可能缺失；相关功能与测试可能不可用或跳过。查看 `doctor.cmd` 的输出。
- 取消、恢复和高级功能未完成完整矩阵验收。已有主流程测试的范围见 [J05_FINAL_ACCEPTANCE_REPORT.md](J05_FINAL_ACCEPTANCE_REPORT.md)。
- 项目许可证及部分源码权属和分发条件尚待权利人确认，公开发布前须完成审核。
