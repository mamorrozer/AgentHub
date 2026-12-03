# fixture 后端实现备注

- `SyntheticBackend`：进程内状态机，窗口 hwnd=1001、pid=4242；点击只有 x/y>0 才加
  presses；`read_ui_tree` 固定 5 节点；用于离线全量测试。
- `FixtureBackend`：调用 `fixtures/fixture_app.ps1`，参数 `-Out/-Token/-Seconds`；
  通过 `ready.json` 判断启动完成；通过 `state.json` 验证动作。
- fixture 的控件位置（客户区，固定 520x380 窗口）：
  TextBox ≈ (26,72)-(476,98)；Button ≈ (26,110)-(146,142)；
  CheckBox ≈ (170,114)-(320,140)；ListBox ≈ (26,160)-(476,320)。
- fixture 写入 `actions.jsonl`，每一行是应用侧观察到的真实事件，可用于交叉验证
  `click` 是否真的命中按钮、`scroll` 是否真的滚动了列表。
