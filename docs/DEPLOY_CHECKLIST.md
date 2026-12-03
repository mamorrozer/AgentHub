# 部署清单 · AgentHub v0.3.0 / P03 可用性层

适用于：在一台已经能跑 v0.3.0-dev 的 Windows 机器上，复核 P03 日常使用能力是否在位。
原则：**只换程序文件，不动 `data\`**；任何一步失败都停下来，用第 6 节回滚。

---

## 1. 部署前（5 分钟）

- [ ] Windows 10/11，官方 CPython 3.12 可用（`py -3.12 -V` 或 `.venv\Scripts\python.exe -V`）
- [ ] 现有安装能起来：`start.cmd` → `http://127.0.0.1:8765` 可打开，`doctor.cmd` 无 FAIL
- [ ] 记下当前版本：`type VERSION.json`（版本号 / build / channel）
- [ ] 备份：把整个 `data\` 复制一份（项目、记忆、权限、运行数据都在里面）
- [ ] 停服务：`stop.cmd`（确认 8765 无监听：`netstat -ano | findstr :8765`）
- [ ] 目标端口空闲；若改端口，先定好 `AGENTHUB_PANEL_PORT`

## 2. 部署（复制，不重装）

- [ ] 用发行包（或集成后的树）覆盖程序文件；**不要**删 `data\`、`config\`、`projects\`
- [ ] 确认新增文件到位：
  - [ ] `agenthub_ux\`（16 个 .py）
  - [ ] `ui\start.html`、`ui\start.js`
  - [ ] `agenthub.cmd`
  - [ ] `scripts\ux_restart.py`
  - [ ] `START_HERE.md`、`docs\DEPLOY_CHECKLIST.md`
- [ ] 确认被改的既有文件只有三处：
  - [ ] `app\server\l05_server.py`（`/start.html` + `/api/l05/ux/*`）
  - [ ] `ui\index.html`（导航加「使用首页」）
  - [ ] `ui\app.js`（`?view=` / `?template=`）
- [ ] 若集成者合并了 N01–N05：按 `RESULT.json` 的合并顺序先合 N 系列，再合 P03

## 3. 首次启动验收

```bat
agenthub.cmd status
agenthub.cmd doctor
agenthub.cmd start
```

- [ ] `status` 打印的版本 = `VERSION.json`，数据根 = 预期的 `data\`
- [ ] `doctor` 无 FAIL；WARN 逐条有“修复”，至少接受“digest DRIFT”（开发副本正常）
- [ ] `http://127.0.0.1:8765/start.html` 能打开，顶部显示版本 / 构建 / 数据根 / PID
- [ ] 原控制台 `http://127.0.0.1:8765/` 正常，导航第一项是「使用首页」
- [ ] 点“重启”：页面恢复后 PID 变化（`agenthub.cmd status` 对比）
- [ ] 点“停止”后再 `start`：能正常回来
- [ ] 项目列表能看到原有项目；新建一个测试项目后能删/忽略，不影响原数据

## 4. 功能抽查（每项 1 分钟）

- [ ] 项目：`agenthub.cmd new "..."` 生成 `projects\<name>\project.json`；`import` 的 `link` 模式不复制文件
- [ ] 客户端：`agenthub.cmd clients` 列出 7 个；向导只给命令，不接收密钥
- [ ] 远程草稿：没有 N02 配置时显示“未配置”，有账本时只显示条数与到期时间
- [ ] 四个工作流：`agenthub.cmd workflows` 四个入口都在；未合并 N04 时标“未集成”
- [ ] 报告：`agenthub.cmd report` 输出状态 / 失败原因 / 产物 / 下一步
- [ ] 低成本：`agenthub.cmd cost off` → `status` 变 false → `cost on` 还原；`config\cost_mode.json` 的其它键不变，`data\ux\backups\` 多一份备份
- [ ] 独立窗口：`agenthub.cmd open --workspace` 打开浏览器窗口（不进 VM）
- [ ] VM：`agenthub.cmd vm` 未就绪时给“浏览器轻量模式”入口与原因
- [ ] 更新保护：`update-check --snapshot` 后随便改一个项目文件，`--compare` 能看出来

## 5. 升级（下一次）

1. `agenthub.cmd update-check --snapshot > before.json`
2. 停服务、备份 `data\`、覆盖程序文件
3. `agenthub.cmd update-check --compare` → 只有程序文件变化，`projects / memory / permissions / runtime-data / config / personal-registry` 应为 0 变化
4. `agenthub.cmd doctor` → 无新增 FAIL

## 6. 回滚

- 覆盖回旧程序文件，`data\` 保持不动（本次部署不改数据结构，回滚不需要恢复数据）
- 若曾用 `cost on/off`：`config\cost_mode.json` 有备份在 `data\ux\backups\`，按需还原
- 若端口/进程异常：`agenthub.cmd stop` → 检查 8765 监听 → `start.cmd`

## 7. 不做什么（交付边界）

- 不修改发行版目录、不创建 VM、不安装大型依赖
- 不新增真实模型请求；不 push GitHub
- 不在面板增加批准 / 预算 / 授权入口（`UX_FORBIDDEN` 兜底）
- 不自动绕过本地独立审批，不自动重跑失败任务

## 8. 故障速查

| 现象 | 先查 | 修复 |
|---|---|---|
| `start` 立刻退出 | `scripts\state\l05.log` 尾部 | 端口占用 → 换 `AGENTHUB_PANEL_PORT`；缺依赖 → 重跑 `install.cmd`（包内 wheels 离线补装） |
| `/start.html` 404 | `l05_server.py` 是否含 `start.html` 分支 | 覆盖正确的 `l05_server.py`；`ui\start.html` 是否存在 |
| 首页 501 `UX_UNAVAILABLE` | `python -c "import agenthub_ux"` | 确认 `agenthub_ux\` 在程序根、`PYTHONPATH` 含程序根 |
| 重启后 PID 不变 | `scripts\state\ux-restart.log` | 确认 `scripts\ux_restart.py` 存在；用 `agenthub.cmd restart` 直连 |
| 报告说产物缺失 | `state.json` 的 artifacts 路径 | 相对项目根；确认文件未被移动 |
| 成本开关拒绝写 | `config\cost_mode.json` 的 schema | 必须是 `agenthub.cost_mode/1`；否则手工修正或重装 N05 |
