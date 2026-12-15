# S05 架构

S05 在既有 K06（Browser MCP）、L03（工具网关）之上只做“工作空间”这一层：给每个工程/任务
一个可看、可停、可归档的独立浏览器。它不改 K06，也不接管用户的日常浏览器。

## 一个工作空间是什么

```
工作空间 (wsId)
├── 独立 profile        <var>/workspaces/<ws>/browser_home/profiles/task-<ws>
├── 独立 K06 home       <var>/workspaces/<ws>/browser_home
│   ├── evidence/<task>/  (events.jsonl / summary.json / screenshots)
│   ├── downloads/<task>/
│   └── uploads/          (唯一允许上传的根)
├── 独立 Node 桥接进程   <var>/workspaces/<ws>/logs/bridge.log
├── 独立 live 帧        <var>/live/<ws>/frame.jpg
└── 独立归档            <var>/archive/<ws>/run-<stamp>/
```

一个工作空间一个 K06 实例，因此 profile、home、代理、证据目录天然隔离；关闭工作空间 =
关闭桥接进程 = K06 `workspace.close()` 释放浏览器，用户自己的 Chrome/Edge 不受影响。

## 模块分层

| 层 | 文件 | 职责 |
| --- | --- | --- |
| 入口 | `cli.py` / `__main__.py` | start / demo / acceptance / stop / 单条命令 |
| 服务 | `service.py` | 127.0.0.1 面板：cookie 配对、状态、帧、SSE、策略、归档、动作 |
| 编排 | `manager.py` | 工作空间生命周期、放置、限流、快照合并、动作分派 |
| 浏览器 | `bridge.py` + `node/browser_bridge.mjs` | 换行 JSON RPC，唯一与 K06 交互的进程 |
| 策略 | `policy.py` | 只读展示 K06 判定；离线时读证据重建，绝不放宽 |
| 档案 | `archive.py` | run 目录、`manifest.json` 逐文件 sha256 |
| 证据流 | `store.py` | 增量 tail `events.jsonl`，去重后转 UI 操作摘要 |
| 隔离 | `profiles.py` | 生成/校验 profile，识别并拒绝用户日常 profile |
| 显示 | `monitors.py` + `node/ui_window.mjs` + `window.py` | 枚举显示器、放置 AI 浏览器与工作空间窗口 |
| 合成站点 | `site.py` + `fixtures/site` | 仅 localhost 的练习站点（表单/标签页/下载/上传） |

## 桥接协议

stdin/stdout 一行一个 JSON：

```json
{"id": 7, "op": "frame", "args": {"taskId": "ws-..."}}
{"id": 7, "ok": true, "result": {"hash": "...", "path": "...", "bytes": 31221}}
```

启动时先发 `{"id":0,"op":"ready"}` 完成握手；`shutdown` 之后进程退出。Python 侧
`Bridge.request()` 在 Condition 上等待对应 id，超时给 `BRIDGE_TIMEOUT`，进程死亡给
`BRIDGE_DOWN`。

## 减少重复传输

- 实时帧：桥接直接 `page.screenshot({type:'jpeg',quality:68})`，**不写 K06 evidence**，
  返回内容 hash；`sinceHash` 相同则只回 `unchanged:true`。HTTP 层再加 ETag/304。
- DOM / Accessibility Tree：完整负载落在 `<ws>/payloads/<op>-<ts>-<hash8>.json`，RPC 只回
  `{hash, rawId, bytes, summary, preview}`；同 hash 未 `force` 时回 `unchanged`；UI 的“读取原文”
  走 Python `fetch_raw` 从磁盘分页，不再经过浏览器。（沿用 L03 `src/shaping.mjs` 的
  raw-store + 分页 `fetch_raw` 思路，不复制其实现。）
- 操作摘要：Python 按字节 offset 增量读 K06 `events.jsonl`，用 `ts|type|op` 去重，不会重放历史。

## 显示与双屏

显示器枚举用 `System.Windows.Forms.Screen`（与 K06 同源），桥接启动时把同一份列表通过
`AGENTHUB_BROWSER_MONITORS_OVERRIDE` 传给 K06，保证“AI 浏览器放置”和“工作空间窗口放置”
判定一致。

- AI 浏览器窗口：K06 `task.display({action:'move'})`，再按显示器矩形分类为
  `real_dual_verified` / `real_dual_available_not_used` / `real_dual_offscreen` /
  `single_screen_simulated`。
- 工作空间窗口：`node/ui_window.mjs` 用独立 profile 启动 Playwright 窗口，
  `--window-position/--window-size` 先定位，再用 `SetWindowPos(SWP_NOACTIVATE)` 对齐，最后读回
  窗口矩形校验（容差 8px）。只动自己的 HWND。

## 归档

关闭/取消/手动归档都会生成：

```
run-<stamp>/
├── results/results.json     验收或任务结果（可后注入）
├── screenshots/*.png        K06 证据截图
├── downloads/*              下载产物
├── frames/*.jpg             最近实时帧
├── ui/*.png                 面板三个状态的截图
├── logs/{events.jsonl,ops.jsonl,summary.json,meta.json}
└── manifest.json            逐文件 sha256 + counts
```
