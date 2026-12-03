# win32 后端实现备注

- 坐标：所有输入坐标是目标窗口**客户区**坐标。`_hit()` 用
  `RealChildWindowFromPoint` 找直接子控件，再 `MapWindowPoints` 转换。
- 输入方式：`PostMessageW`。不调用 `SetForegroundWindow`、不 `SetCursorPos`。
- 双击：先发 `WM_LBUTTONDBLCLK` 到顶层，再向子控件发 down/up/dblclk/up。
- 滚轮：`wParam=(delta&0xFFFF)<<16`，`lParam` 用屏幕坐标（`ClientToScreen`）。
- 截图：`PrintWindow(PW_RENDERFULLCONTENT)`；GDI 32bpp 为 bottom-up BGRA，
  先翻行再取 RGB；PNG 用 zlib 手写（与 K04 canvas 的编码方式一致）。
- 大小：默认等比缩到 `max_width=1600`（最近邻），原始尺寸记在 `native_size`。
- 身份：每次输入前后 `validate()` 检查 hwnd 存在、pid 不变、title 不变。
- 前台兜底：`_foreground_allowed()` 三重闸门；`_foreground_mouse()` 才用 `SendInput`。
