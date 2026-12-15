# AgentHub · GitHub Pages 展示站点

GitHub 仓库首页只能先显示文件列表；这个目录提供一份独立的项目展示页，让第一次访问的人先看到「这是什么、现在能做什么、证据在哪」。
纯 HTML + CSS + 原生 JavaScript，无框架、无构建依赖。

## 目录

```text
website/
├── index.html              # 单页站点：首屏 / 双层架构 / 资源池 / 设计取向 / 能力矩阵 / 边界 / 证据 / Roadmap
├── assets/
│   ├── css/site.css        # 全部样式（深色科技风，与 4K 架构图同一套配色）
│   ├── js/site.js          # 顶栏、移动端导航、锚点高亮、滚动出现、全屏看图、命令复制
│   └── img/favicon.svg     # 站点图标（本目录自有）
├── preview.ps1             # 本地预览：模拟 /AgentHub/ 子路径
└── README.md               # 本文件
```

架构图与界面截图**不在本目录存放**，构建时从 `docs/assets/` 复制（`assets/img/*.png|*.jpg` 已在 `.gitignore` 中排除，避免同一张图提交两份）。

## 本地预览

```powershell
pwsh website/preview.ps1              # http://127.0.0.1:8080/AgentHub/
pwsh website/preview.ps1 -Port 8090   # 换端口
pwsh website/preview.ps1 -Root        # 不加子路径，直接看站点根
```

脚本会先把 `docs/assets/` 里的图片复制到 `website/assets/img/`，再把站点组装到 `.preview/AgentHub/` 并起静态服务。
直接用 `file://` 打开 `website/index.html` 也能看，图片会回退到 `../docs/assets/`，但**不要**用这种方式验收子路径。

## 部署（GitHub Pages，项目子路径）

`.github/workflows/pages.yml` 是部署草案，默认**只手动触发**，且只有输入 `publish` 时才真正部署：

1. 仓库 **Settings → Pages → Build and deployment → Source** 选择 **GitHub Actions**。
2. **Actions → pages (manual preview) → Run workflow**：
   - `confirm_publish` 留空或填其他值 → 只构建并上传 artifact，用于审查；
   - `confirm_publish` 填 `publish` → 构建 + 发布到 `https://mamorrozer.github.io/AgentHub/`。
3. 审查通过后，如需自动发布，再把 `pages.yml` 的触发条件从 `workflow_dispatch` 扩展为 `push`（限定分支与路径），这是后续决策，不在本任务范围。

### 为什么能直接兼容 `/AgentHub/` 子路径

- 站点里所有内部链接都是相对路径（`assets/...`、`#anchor`），没有以 `/` 开头的站点根绝对路径；workflow 里有一道 `grep` 检查会拒绝这类写法。
- 文档类链接直接指向 GitHub 上的 `blob/main/`，不依赖 Pages 站点根。
- artifact 由 `website/` 组装而成，`docs/` 不随站点发布，因此页面里不会出现只在仓库内有效的相对路径。

### 构建期资源复制

```text
docs/assets/agenthub-architecture.png → _site/assets/img/agenthub-architecture.png
docs/assets/agenthub-workbench.jpg    → _site/assets/img/
docs/assets/agenthub-testing.jpg      → _site/assets/img/
```

架构图由并行任务 A08 提交到 `docs/assets/agenthub-architecture.png`；本分支只引用该路径，不复制文件进入版本库。若该文件尚未合并，本地预览会提示缺图，页面显示为破图占位——这是预期的中间状态，不代表站点写错。

## 内容口径

页面上的每个能力都标了阶段，与仓库 `AGENTHUB_CAPABILITIES.md` 保持一致：

| 页面标签 | 含义 | 对应文档口径 |
| --- | --- | --- |
| 已验证 | 有本机可复现的真实证据或真实只读观测 | 已验证 |
| 待验证 | 代码与门控在，真实外部链路未跑通 | 已实现待验证 |
| 适配器 | 依赖未部署或资格未确认，默认 fail-closed | 适配器阶段 |
| Planned | 只有路线图条目 | 规划阶段 |

没有实现的能力不会写成能力：自动派单、异步回调、跨会话无人值守、生产宿主部署、生产级认证都明确标为 Planned / 未部署。

## 自检清单

- 桌面 1440px 与移动 390px 下无横向滚动、无元素重叠。
- 七个锚点（架构 / 资源池 / 设计取向 / 能力矩阵 / 边界 / 验收证据 / Roadmap）都能跳转并正确高亮。
- 表格在窄屏改为逐条堆叠（能力名 / 说明 / 阶段），不需要横向滑动。
- 支持键盘：`Tab` 可依次聚焦导航、按钮、卡片链接；`Esc` 关闭全屏看图与移动端菜单。
- `prefers-reduced-motion: reduce` 下关闭滚动动画。
- 各页面只依赖 `index.html`、`assets/css/site.css`、`assets/js/site.js`、`assets/img/*`。

## 不做什么

- 不改 `README.md`、业务源码与 `.github/workflows/release-check.yml`。
- 不引入 npm 依赖、打包器或前端框架。
- 不在任务内自动部署、不 push。