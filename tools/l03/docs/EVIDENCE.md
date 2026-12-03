# L03 证据清单

所有证据都在本机 L03 工作区，路径可直接打开。没有在线模型调用，没有公网访问，没有真实浏览器登录态。

## 1. 端到端演示

最新目录：`evidence\demo-202612021325067`

| 文件 | 内容 |
| --- | --- |
| `report.md` | 22 项检查的可读汇总，含工具数 39、能力档案、副屏模式 |
| `report.json` | 完整结构化结果：Controller 状态、网关工具列表、policy revision、display 结果 |
| `gateway.json` | 本次演示实际使用的网关配置（browser + file_read） |
| `policy.json` | 演示结束后的已撤销 policy（projects 为空） |
| `project\` | 真实 Controller 执行过的合成工程，含 `inputs\requirements.json`、`src\calc.py`、`.agenthub_personal\events.jsonl` |
| `gateway\audit\gateway.jsonl` | 网关审计，只记录路由/结果大小，不记录参数与内容 |
| `gateway\browser\evidence\leader-web\` | 表单任务事件、summary、`screenshots\001-form-submitted.png` |
| `gateway\browser\evidence\leader-download\` | 自动下载任务事件、`download_event` / `download_saved` |
| `gateway\browser\downloads\leader-download\_.._escape.txt` | 恶意文件名清洗后的实际落盘，仍在授权下载根内 |
| `gateway\browser\logs\proxy.jsonl` | 代理层放行/阻断记录 |
| `gateway\browser\evidence\leader-screen\events.jsonl` | `display_info` / `display_move`，真实副屏移动 |
| `gateway\raw\*.json` | 被截断结果的原文，可由 `tools_fetch_raw` 分页取回 |

关键结果：

```text
steps: 22
failed: []
toolCount: 39
capabilities: browser + file_read
displayMode: real_dual_verified
policy.revoked_read_denied: PASS（返回 E_PROJECT）
policy.revoked_visible: PASS（工具仍可见，但调用被拒）
controller status: COMPLETED:2, all_completed:true
controller dispatch: ok:false / TASK45_EXTENSION_ERROR（扩展钩子非致命，最终状态以 get_status 为准）
```

## 2. 测试基线

目录：`evidence\baselines`

| 日志 | 结果 | 说明 |
| --- | --- | --- |
| `L03_tests_14_final.log` | 14/14 | 网关、文件策略、浏览器硬化、display、生命周期 |
| `K06_final_17.log` | 17/17 | 补丁后 K06 原测试 |
| `K06_before_17.log` | 17/17 | 补丁前基线 |
| `K06_after_17.log` | 17/17 | 补丁后早期运行 |
| `K06_proxy_probe.log` | 通过 | 重定向/代理探针 |
| `K07_final_43.log` | 43/43 | K07 原测试（未改 K07） |
| `K07_before_43.log` | 43/43 | K07 基线 |

说明：K07 的 `identity checks reject ... inode drift` 在 inode 超过 `2^53` 时可能因 JS Number 精度把 `ino+1` 舍入成同一个值，从而偶发失败；重跑即通过。这是 K07 测试自身的环境敏感点，不是 L03 改动导致，K07 源码未改。

另有一次演示重跑，STEP-01 被判 `UNCERTAIN` 但 `inputs\requirements.json` 已生成；同一演示重试后 22/22 通过。该失败目录 `evidence\demo-202612021324269` 保留为负证据，未修改 Controller。

## 3. 关键探针

`tools\` 下保留了以下可复现探针：

| 探针 | 用途 |
| --- | --- |
| `smoke.mjs` | 网关启动、工具列表、policy 读取 |
| `read_probe.mjs` | 文件读取与截断/rawId |
| `info_probe.mjs` | K07 server info、pathSecurity 声明 |
| `browser_probe.mjs` | 浏览器任务生命周期 |
| `route_probe.mjs` | 证明 `context.route` 看不到 302 跳转 |
| `display_probe.mjs` | 显示器探测与分类 |
| `controller_probe.mjs` | Controller 工具/客户端能力 |
| `controller_flow_probe.mjs` | Controller init/create/dispatch/status |
| `pause_probe.mjs` | 暂停/恢复/停止 |
| `read_calc_probe.mjs` | K07 alias 路径语义（`src/src/calc.py`） |
| `k06_hash_compare.mjs` | 对比 K06 原 manifest 与补丁后哈希 |

## 4. 完整性

- L03 自身：`SHA256SUMS.txt`
- 演示目录：`evidence\demo-202612021325067\SHA256SUMS.txt`
- K06 补丁哈希：`docs\BROWSER_PATCH.md`
- K06 原 `MANIFEST.json` / `SHA256SUMS.txt` 保留为补丁前基线，未覆盖。

## 5. 复现命令

```powershell
cd <AGENTHUB_LAB>\next_integration\L03_tools
node --test tests\*.test.mjs
node tools\demo.mjs

cd <bundle>\tools\browser
npm test

cd <bundle>\tools\local_bridge
npm test
```

演示会写入新的 `evidence\demo-<timestamp>`，不会覆盖本目录。
