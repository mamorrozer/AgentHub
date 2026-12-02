# AgentHub UI 设计系统（V1.4.1 / P05）

本文件记录面板的视觉基准、组件约定与可复现的截图/检查方式。样式实现集中在
`personal/panel/skin.css`，加载顺序为 `style.css` → `v14.css` → `skin.css`。
P05 只做样式与信息层，不改后端接口、不重写业务逻辑。

## 1. 目标

1. 三个优先页面一眼可用：**概览（home）**、**运行（run）**、**资源与配置（resources）**。
2. 高级能力（对话与计划、产物与测试、记忆、工具、高级 DAG）保留可达，不藏在弹窗里。
3. 浅色/深色都清晰；错误、阻塞、未确认不能被“完成/绿色”掩盖。
4. 390px 窄屏不出现整页横向滚动；副作用是项目列表改为抽屉。
5. 任何不可观察的数值显示 `UNKNOWN`，不用推测值填充。

## 2. 设计令牌

| 用途 | 浅色 | 深色 |
| --- | --- | --- |
| 主色 / 悬停 | `#315CCF` / `#274BB0` | 同左（深色下文字用 `--ah-run:#8FA9FF`） |
| 页面底色 | `#F7F8FA` | `#121821` |
| 卡片 | `#FFFFFF` | `#1C2532` |
| 主文字 | `#1C2638` | `#E7EDF6` |
| 次要文字 | `#687489` | `#9AA7BC` |
| 边框 | `#E3E7EE` | `#2C3646` |
| 浅底块 | `#EEF2FB` | `#202B3B` |
| 成功 / 警告 / 错误 | `#2E7D5B` / `#9A6400` / `#B03A34` | `#67C79A` / `#E0B36A` / `#F0847D` |

- 圆角 `12px`（卡片）/ `10px`（内嵌块）/ `8px`（输入）。
- 间距基线 `8px`；卡片内边距 16–18px。
- 侧栏宽 `236px`（≤1080px 时 200px，≤860px 改为 280px 抽屉）。
- 字体：`Microsoft YaHei` → `Noto Sans CJK SC` → `PingFang SC` → `system-ui`。
- 深色模式两条入口：系统 `prefers-color-scheme: dark`，或手动 `html[data-theme="dark"]`；
  手动选择写入 `localStorage`，`?theme=light|dark` 可强制用于截图/演示。

## 3. 布局与页面

```
topbar（品牌 / 执行模式 / 连接状态 / 自检 / 导入 / 新建）
└ layout（grid: 236px + 1fr）
  ├ sidebar（项目搜索、项目列表、并行运行、并行集成、额度）
  └ main
    ├ project-head（当前项目、路径、模式与进度徽章）
    ├ tabs（概览 · 运行 · 资源与配置 · 对话与计划 · 产物与测试 · 记忆与会话 · 工具与工作流 · 高级 DAG）
    └ tab-panel × 8
```

### 概览页
1. **开始一个任务**（`#homeGoalText` + 执行模式 + `预览计划 →`）：复用对话入口，
   不在首页新造计划逻辑；点击后切到“对话与计划”并调用 `sendChat()`。
2. **状态卡**（完成步骤、运行中、待处理错误、产物）：全部来自 `/api/v14/home`。
3. 当前项目目标、下一步计划、正在运行的任务。

### 运行页
1. 顶部指标条（`#runStats`）：进度、进行中、待执行、异常、尝试次数。
   “异常”计数大于 0 时数值使用错误色，避免绿色完成掩盖失败。
2. 看板四列：进行中 / 待执行 / 完成 / 异常（异常包含 FAILED、BLOCKED、UNCERTAIN、CANCELLED）。
3. 任务明细表：状态、Agent、模型、尝试、耗时、原因码/错误摘要。
4. 控制按钮沿用原有 `/api/run`、`/api/control`，未新增后端调用。

### 资源与配置页
| 区块 | 数据来源 | 说明 |
| --- | --- | --- |
| 执行模式与预算 | `/api/v14/modes` | `budget`、`max_parallel`、`max_repair_rounds`、`timeout_seconds`、`review_policy_label`、`allowed_models` |
| 客户端与额度 | `/api/capabilities` | 状态优先取 `status`，退回 `real_status`；版本与额度缺失即 `UNKNOWN` |
| 并行集成状态 | `/api/v14/adapters` | TASK40/41/42 上游是否真正接管 |
| 额度与统计 | `/api/quota` | 额度、预算使用；Token 不混入请求次数 |

### 窄屏（≤860px）
- 侧栏改为左抽屉，顶栏出现“☰ 项目”；点击遮罩或选择项目后关闭。
- 顶栏隐藏“已连接/环境自检”，保留“导入工程/新建项目”。
- 首页输入区按钮占满整行；看板单列；页签横向滚动。
- `html, body { overflow-x: hidden; }` 只作为兜底，实际布局在 390px 下
  `scrollWidth == innerWidth`（见验收报告）。

## 4. 组件约定

- 状态徽章：`::before` 圆点 + 文本标签，颜色只表达状态，不靠色块大面积铺底。
- 表格：表头 12px 次要色，行分隔用边框色；长路径允许 `mono` 等宽字体。
- 表单：输入统一浅底/深底 + 边框色，不沿用旧样式里的写死白底。
- 提示条（`.msgbox`）：右下角浮层，浅/深色都使用卡片色与主文字色；
  `[hidden] { display: none !important; }` 保证 `hidden` 属性不会被旧 `display` 规则覆盖。
- 老页面兼容：`style.css`/`v14.css` 的 `--bg/--surface/--line/--text/--blue/...`
  在 `skin.css` 中桥接到新令牌；深色下同时覆盖 `--blue-soft` 等浅色块。

## 5. 复现截图与检查

面板启动（任选其一）：

```powershell
python personal\panel\server.py --port 8797
# 或
$env:AGENTHUB_PANEL_PORT = "8797"; .\start.cmd
```

截图（自动拉起无头 Edge + CDP 精确视口，输出 PNG）：

```powershell
$p = [uri]::EscapeDataString("projects/V14词频统计")
node scripts\ui_screenshot.mjs "http://127.0.0.1:8797/?project=$p&tab=home&theme=light" docs\screenshots\01-overview-light-1440.png 1440 900
node scripts\ui_screenshot.mjs "http://127.0.0.1:8797/?project=$p&tab=run&theme=dark" docs\screenshots\02-run-dark-1440.png 1440 900
node scripts\ui_screenshot.mjs "http://127.0.0.1:8797/?project=$p&tab=resources&theme=light" docs\screenshots\03-resources-light-1440.png 1440 900
node scripts\ui_screenshot.mjs "http://127.0.0.1:8797/?project=$p&tab=home&theme=light" docs\screenshots\04-mobile-390.png 390 844
```

只读冒烟检查（布局溢出、页签、资源页、运行指标、DAG、主题切换、JS 错误）：

```powershell
node scripts\ui_check.mjs "http://127.0.0.1:8797/"
```

默认使用 `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`；
可用 `AGENTHUB_EDGE_EXE` 指定其他 Edge/Chromium。

## 6. 文件清单

- `personal/panel/skin.css`：设计令牌、组件覆盖、深色、响应式、抽屉、资源页。
- `personal/panel/index.html`：挂载 `skin.css`；新增任务输入卡、资源页签、运行指标容器、
  主题切换按钮、移动端“项目”按钮。
- `personal/panel/app.js`：`loadResources()`、主题切换、首页任务入口、运行指标、抽屉交互。
- `scripts/ui_screenshot.mjs`：可重复截图。
- `scripts/ui_check.mjs`：可重复 UI 冒烟检查。
- `docs/screenshots/`：本轮截图（见验收报告）。

## 7. 边界

- 不改后端 API、不新增模型调用；截图与检查都只读。
- 截图命令需要本机 Edge；Linux CI 不跑 UI 截图，只跑可跨平台的结构测试。
- 没有引入构建工具或前端框架，仍是纯 HTML/CSS/JS，便于从源码直接运行。
