# AgentHub V1.4 Planner 合并说明

本模块位于独立开发目录 `<dev-root>_parallel\planner`，未修改主线 `<dev-root>\lab\agenthub_v1_personal` 与发布基线 `<dev-root>\release\AgentHub_V1.3_Personal`。

## 1. 包引入方式

将 `agenthub_planner/` 复制到 `<dev-root>\lab\agenthub_v1_personal\agenthub_planner\`（或保持在 `PYTHONPATH` 中）。由于 `baseline.py` 自动定位主线根目录，合并后无需修改内部逻辑。

## 2. 挂载到面板服务 (`personal/panel/server.py`)

在 `personal/panel/server.py` 顶部导入：

```python
from agenthub_planner import panel_api as planner_api
```

在 `PanelHandler.do_GET` 中添加：

```python
if path.startswith("/api/planner/"):
    status_code, body = planner_api.handle_get(path, qs)
    self._send_json(body, status_code)
    return
```

在 `PanelHandler.do_POST` 白名单判断前添加（或将 `/api/planner/*` 纳入分支）：

```python
if parsed.path.startswith("/api/planner/"):
    # 读取 JSON payload 后：
    status_code, body = planner_api.handle_post(parsed.path, payload)
    self._send_json(body, status_code)
    return
```

## 3. 面板 API 端点一览

| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| `GET` | `/api/planner/index?project=<dir>` | 扫描工程目录、源码符号、测试与已有状态 |
| `GET` | `/api/planner/status?project=<dir>` | 获取当前保存的规划与 AgentHub 运行状态 |
| `POST` | `/api/planner/plan` | 生成新规划（支持 `mode: review_first \| auto_execute`） |
| `POST` | `/api/planner/replan` | 增量重规划（保留未受影响已完成步骤） |
| `POST` | `/api/planner/validate` | 校验规划 JSON（可选 `repair: true` 自动修正） |
| `POST` | `/api/planner/approve` | 批准规划并写入 `.agenthub_personal/state.json`（可选 `execute: true`） |
| `POST` | `/api/planner/execute` | 通过 `personal.core.dispatch` 执行已批准的 DAG |
