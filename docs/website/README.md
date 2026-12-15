# AgentHub · GitHub Pages 展示站点

GitHub 仓库首页只能先显示文件列表；这个目录提供一份独立的项目展示页，让第一次访问的人先看到「这是什么、现在能做什么、证据在哪」。
纯 HTML + CSS + 原生 JavaScript，无框架、无构建依赖、无 npm。

- 线上地址（启用 Pages 后）：<https://mamorrozer.github.io/AgentHub/>
- 英文：同址加 `?lang=en`，或点右上角语言按钮（选择会记在 `localStorage`）

## 为什么放在 `docs/website/`

站点原来是仓库根的 `website/`（A09-R2）。R17-D06 把它整体移进 `docs/website/`：

- 仓库根只留 `README.md` 这类第一眼要看的入口，展示站属于文档资产，跟 `docs/assets/` 同级更自然；
- 站点引用的架构图/截图本来就在 `docs/assets/`，两者相邻，部署时的复制关系一眼可读；
- 部署不依赖目录位置：Pages 由 `.github/workflows/pages.yml` 组装 artifact（源设 `GitHub Actions`），站点内全部是相对路径，`/AgentHub/` 子路径无需改写。

如果以后要改成「Deploy from branch → `/docs`」这种传统方式，就得把站点退回 `docs/` 根或改用 `docs/` 作为站点根——**当前方案不依赖那种设置**。

## 目录

```text
docs/website/
├── index.html                 # 单页站点：首屏 / 双层架构 / 资源池 / 设计取向 / 能力矩阵 / 边界 / 证据 / Roadmap
├── status.json                # 展示状态单一来源：版本、发布、阶段、数量、站点地址
├── scripts/showcase_sync.py   # 把 status.json 下发到 status.js / index.html / README 状态块
├── assets/
│   ├── css/site.css           # 全部样式（深色科技风，与 4K 架构图同一套配色）
│   ├── js/i18n.js             # 英文文案（中文原文留在 index.html，切换时按快照还原）
│   ├── js/site.js             # 状态注入、语言切换、导航、锚点高亮、全屏看图、命令复制、视频位
│   ├── data/status.js         # 生成物：window.AGENTHUB_STATUS（勿手改）
│   └── img/favicon.svg        # 站点图标（本目录自有）
├── preview.ps1                # 本地预览：模拟 /AgentHub/ 子路径
└── README.md                  # 本文件
```

架构图、界面截图与演示录像**不在本目录存放**，构建时从 `docs/assets/` 复制（`assets/img/*.png|*.jpg`、`assets/media/` 已在 `.gitignore` 中排除，避免同一份素材提交两次）。

## 状态只有一处来源

版本号、发布状态、控制台视图数、Worker / Controller 工具数、迁移用例、测试函数数都写在 `docs/website/status.json`，由脚本下发：

```powershell
python docs/website/scripts/showcase_sync.py           # 写入 status.js、index.html 的 data-status 文本、README 状态块
python docs/website/scripts/showcase_sync.py --check   # 只校验，漂移则 exit 1（workflow 里会跑这一步）
```

脚本会同时核对 `VERSION.json` 的 `version` / `channel`：两者不一致直接失败，避免把旧版本号发到线上。
`index.html` 里的静态数字只是无脚本时的回退值，正常浏览时由 `status.js` 覆盖。

三段时间口径固定为：**已发布**（GitHub Releases 上一次公开预览）、**当前开发**（本分支候选，未发布）、**目标架构**（R17 目标形态，仍分阶段验收）。任何一处都不写「生产就绪」。

## 中英文切换

- 中文原文写在 `index.html` 的元素里，英文放在 `assets/js/i18n.js`（键名与 `data-i18n` 对应）。
- 切换时脚本按加载时的中文快照还原，因此两种语言都不需要重复维护一遍中文。
- 支持 `?lang=en` 深链、`localStorage` 记忆、`<html lang>` 同步，以及 `aria-pressed` / `aria-label` 更新。

## 演示视频位

`#demo` 区块默认 `hidden`，只有同时满足两个条件才出现：`status.json` 的 `demo.available=true`，且 `assets/media/agenthub-demo.mp4` 能加载出元数据。
仓库里没有真实录像时，`site.js` 会直接把这个区块从 DOM 移除，页面上不会留空白占位。
放置真实录像的方式：把文件放在 `docs/assets/agenthub-demo.mp4`，把 `status.json` 的 `demo.available` 改为 `true`，再跑一次同步脚本。

## 本地预览

```powershell
pwsh docs/website/preview.ps1              # http://127.0.0.1:8080/AgentHub/
pwsh docs/website/preview.ps1 -Port 8090   # 换端口
pwsh docs/website/preview.ps1 -Root        # 不加子路径，直接看站点根
```

脚本依次做四件事：跑状态同步 → 从 `docs/assets/` 复制图片（和存在的演示录像）→ 组装到 `.preview/AgentHub/` → 起静态服务。
直接用 `file://` 打开 `docs/website/index.html` 也能看，图片会回退到 `../assets/`（即 `docs/assets/`），但**不要**用这种方式验收子路径。

## 部署（GitHub Pages，项目子路径）

`.github/workflows/pages.yml` 是部署草案，**默认只手动触发**，且只有 `confirm_publish` 输入 `publish` 时才真正部署：

1. 仓库 **Settings → Pages → Build and deployment → Source** 选择 **GitHub Actions**。
2. **Actions → pages (manual preview) → Run workflow**：
   - `confirm_publish` 留空或其他值 → 只构建并上传 artifact，用于审查；
   - `confirm_publish` 填 `publish` → 构建并发布到 `https://mamorrozer.github.io/AgentHub/`。
3. 启用正式发布前必须先通过总控审查；改成 `push` 自动触发属于后续决策，不在本任务范围。

构建期额外跑两道卡口：`showcase_sync.py --check`（状态漂移即失败）与 HTML 站点根绝对路径 grep（项目子路径 `grep -q 'https://mamorrozer.github.io/AgentHub/'`）。

### 为什么能直接兼容 `/AgentHub/` 子路径

- 站点内所有内部链接都是相对路径（`assets/...`、`#anchor`），没有以 `/` 开头的站点根绝对路径；workflow 的 grep 会拒绝这类写法。
- `canonical` / `og:url` / `hreflang` 写的是完整项目地址 `https://mamorrozer.github.io/AgentHub/`，不是站点根。
- 文档类链接指向 GitHub 上的 `blob/main/`，不依赖 Pages 站点根。
- artifact 由 `docs/website/` 组装而成，`scripts/`、`preview.ps1`、本 README 都不会随站点发布。

### 构建期资源复制

```text
docs/assets/agenthub-architecture.png → _site/assets/img/agenthub-architecture.png
docs/assets/agenthub-workbench.jpg    → _site/assets/img/
docs/assets/agenthub-testing.jpg      → _site/assets/img/
docs/assets/agenthub-demo.mp4         → _site/assets/media/（存在时才复制）
```

架构图由 A08 提交到 `docs/assets/agenthub-architecture.png`，本分支只引用该路径，不在 `docs/website/` 里另存一份。

## 内容口径

页面上的每个能力都标了阶段，与仓库 `docs/AGENTHUB_CAPABILITIES.md` 保持一致：

| 页面标签 | 含义 | 对应文档口径 |
| --- | --- | --- |
| 已验证 | 有本机可复现的真实证据或真实只读观测 | 已验证 |
| 待验证 | 代码与门控在，真实外部链路未跑通 | 已实现待验证 |
| 适配器 | 依赖未部署或资格未确认，默认 fail-closed | 适配器阶段 |
| Planned | 只有路线图条目 | 规划阶段 |

没有实现的能力不会写成能力：自动派单、异步回调、跨会话无人值守、生产宿主部署、生产级认证都明确标为 Planned / 未部署。

能力阶段的**唯一权威**是 `docs/AGENTHUB_CAPABILITIES.md`，版本号与构建号的**唯一权威**是 `VERSION.json`；`status.json` 只做下发，不自己发明口径。最终对外发布前，能力阶段要以总控（D01）的真实验收证据为准：`showcase_sync.py --check` 只能证明三处文字一致，证明不了能力真的跑通，两者不能互相替代。

## 自检清单

- 桌面 1440px 与移动 390px 下无横向滚动、无元素重叠。
- 七个锚点（架构 / 资源池 / 设计取向 / 能力矩阵 / 边界 / 验收证据 / Roadmap）都能跳转并正确高亮。
- 表格在窄屏改为逐条堆叠（能力名 / 说明 / 阶段），不需要横向滑动。
- 支持键盘：`Tab` 可依次聚焦导航、语言按钮、卡片链接；`Esc` 关闭全屏看图与移动端菜单，关闭后焦点回到触发元素。
- 语言按钮：`aria-pressed` 反映当前语言，切换后 `<html lang>` 与屏幕阅读器播报同步。
- `prefers-reduced-motion: reduce` 下关闭滚动动画；`prefers-contrast: more` 下提高对比度。
- 站点只依赖 `index.html`、`status.json`（构建期）、`assets/css/site.css`、`assets/js/{i18n,site}.js`、`assets/data/status.js`、`assets/img/*`。

## 不做什么

- 不改核心业务代码、授权、预算与安全门禁；不改 `.github/workflows/release-check.yml`。
- 不引入 npm 依赖、打包器或前端框架。
- 不在任务内自动部署、不 push。