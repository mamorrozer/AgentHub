# P05 UI 视觉与可用性验收报告

日期：2026-12-01
范围：`<repo>`（独立产品候选树）
约束：不改后端接口、不重写业务逻辑、不调用任何真实模型、不消耗 Gemini/Antigravity 额度。

## 1. 结论

P05 的三页优先布局（概览 / 运行 / 资源与配置）已在现有面板上落地，浅色与深色、
1440 / 1280 / 390 三档均通过只读检查：

- `node scripts/ui_check.mjs`：**14 项全部 PASS**（无整页横向溢出、三页签存在、DAG 可达、
  资源页有模式卡、运行页有指标、主题切换生效、无 JS 运行错误）。
- `python -m unittest discover -s tests`：**66 tests OK（skip 1）**。
- `python scripts/portability_scan.py`：**runtime 0 / docs 301**（退出码 0）。
- 未新增 API、未改动 `/api/v14/*`、`/api/run`、`/api/control` 的调用方式。

## 2. 截图证据（`docs/screenshots/`）

| 文件 | 尺寸 | 内容 |
| --- | --- | --- |
| `01-overview-light-1440.png` | 1440×900 | 浅色概览：任务输入卡、四个状态卡、目标、下一步、侧栏项目 |
| `02-run-dark-1440.png` | 1440×900 | 深色运行：进度/进行中/待执行/异常/尝试指标 + 四列看板 + 明细表 |
| `03-resources-light-1440.png` | 1440×900 | 浅色资源：三档执行模式预算、客户端状态表（NOT_RUN/VERIFIED/QUOTA_BLOCKED 等真实值） |
| `04-mobile-390.png` | 390×844 | 窄屏概览：抽屉按钮、单列输入、两列状态卡，无整页横向滚动 |
| `05-overview-dark-1280.png` | 1280×800 | 深色概览 |
| `06-resources-dark-1280.png` | 1280×800 | 深色资源页 |
| `07-mobile-run-dark.png` | 390×844 | 窄屏深色运行页 |

截图均由 `scripts/ui_screenshot.mjs`（无头 Edge + CDP 精确视口）生成，命令见
`docs/UI_DESIGN_SYSTEM.md`。截图使用 fixture 项目 `projects/V14词频统计`（6/6 完成、
9/9 产物），不修改该项目的状态。

## 3. 本轮修复的真实问题

1. **`hidden` 属性失效**：旧 `style.css` 中 `.msgbox { position: fixed; top:76px }` 的
   `display` 规则覆盖了 `hidden`。深色/浅色下首次启动提示会把整块区域拉成白底浮层
   （右 267×748px），遮挡页面右侧。修复：`skin.css` 末尾 `[hidden]{display:none!important}`，
   并给 `.msgbox` 补 `top:auto; color:var(--ah-text)`。这是功能级缺陷，不只是样式。
2. **旧样式写死浅色**：`style.css` 的 `input/select/textarea`、`.modal-card`、
   `.kanban-card:hover`、`.artifact-item:hover` 等使用 `#fff`；深色下出现白块与
   深底深字。修复：把旧变量 `--bg/--surface/--surface-2/--line/--text/--muted/--blue/...`
   桥接到新令牌，并覆盖硬编码背景/边框与 `--blue-soft` 等浅色块。
3. **资源页字段错配**：面板模式接口字段是 `budget / max_repair_rounds / review_policy_label`，
   初版误用 `max_steps / max_repairs`，导致“最大步骤”空白；已改为真实字段。
4. **状态列全 UNKNOWN**：`/api/capabilities` 返回 `agents[].real_status`，初版只读 `status`；
   现优先取 `status`，缺失退回 `real_status`，截图中可见 `NOT_RUN / VERIFIED /
   NO_SESSION_CONTEXT / QUOTA_BLOCKED / MANUAL_REQUIRED / DISABLED`。
5. **390px 横向溢出**：顶栏按钮、首页按钮行、看板列把页面撑出视口。修复：≤860px
   抽屉侧栏 + 隐藏非必要顶栏按钮 + 输入按钮整行 + `overflow-x:hidden` 兜底；
   检查实测 `scrollWidth == innerWidth`（390）。
6. **测试残留项目**：跑单测会在 `projects/` 生成 `imp_external_<pid>`、`cn_demo_<pid>`
   临时工程，已手工清理 4 个目录；P10 前应让测试改用临时目录或自动清理（见剩余问题）。

## 4. 检查记录（可复跑）

```powershell
cd <repo>
node --check personal\panel\app.js          # 0
python scripts\portability_scan.py          # runtime 0 / docs 301，exit 0
python -m unittest discover -s tests -p "test_*.py" -q   # 66 tests, OK (skipped=1)
node scripts\ui_check.mjs "http://127.0.0.1:8797/"       # 14 PASS, failed=0
```

`ui_check.mjs` 覆盖：

- 1440 / 1280 / 390 三档：`scrollWidth <= innerWidth + 1`；
- 三档均存在 `home / run / resources`，且 `dag` 可达；
- 资源页点击后能渲染 ≥1 张模式卡；
- 运行页 `#runStats` ≥4 张指标卡；
- 高级 DAG 切换后编辑器存在；
- 主题按钮点击后 `data-theme` 变为 dark/light；
- 全程无 `Runtime.exceptionThrown` / `console.error`。

## 5. 尚未完成 / 已知限制

1. **只在 Edge（Chromium）验证**；Firefox/Safari 未测。UI 检查依赖本机 Edge，
   Linux CI 只能跑结构测试（P10 会补）。
2. **没有视觉回归基线**：当前靠截图人工检查与 `ui_check` 的结构断言，
   没有像素级 diff。若后续改样式，需要重新出图对比。
3. **没有在“干净 Windows 用户”上重跑 UI**：P02/P03 的两目录安装测试在已有开发机上完成，
   干净账户/虚拟机仍未实测（与 PORTABILITY_REPORT 的剩余问题一致）。
4. **测试会写 `projects/`**：`test_personal_workbench.py` 导入工程使用 pid 命名目录，
   跑完不清理；本轮已手工清理。P10 应改为临时目录 + tearDown。
5. **`UNKNOWN` 是设计选择**：客户端额度、Token、版本不可观察时保持 UNKNOWN；
   截图中的 `UNKNOWN` 不是占位符缺失，而是后端明确不编造。
6. **任务包中的“UI 三页”参考图与现面板信息密度不同**：本轮沿用现有 8 页签与 API，
   没有照搬参考图的全部卡片（例如独立的“执行资源三卡”与“事件时间线”），
   但把对应信息放进了运行页指标与资源页；若后续主集成要求像素级复刻，需要单列迭代。
