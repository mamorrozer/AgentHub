# 副屏显示预留（AgentHub Desktop）

K06 只负责“可见浏览器窗口”的创建与窗口边界控制，不实现 Electron 嵌入。以下能力已实现并经本机验证：

## 已实现

`browser_display`：

- `action=info`：返回
  - `windowId`（Chromium 窗口 ID）
  - `bounds`（`left/top/width/height/windowState`）
  - `screen`（`width/height/devicePixelRatio`）
  - `secondaryTarget`（来自 `AGENTHUB_BROWSER_SECONDARY_BOUNDS`）
- `action=move`：`x/y/width/height`，通过 CDP `Browser.setWindowBounds` 移动窗口；缺省值读取 `AGENTHUB_BROWSER_SECONDARY_BOUNDS=x,y,w,h`。

只有 `headless:false` 的任务可用；headless 下返回 `UNSUPPORTED`，提示重建任务。

## AgentHub Desktop 接入步骤（建议）

1. 用 Electron `screen.getAllDisplays()` 取副屏 `bounds`，拼成 `AGENTHUB_BROWSER_SECONDARY_BOUNDS`（或直接传 `x/y/width/height`）。
2. `browser_open({ headless:false })` 后调用 `browser_display({ action:"move" })`，窗口即出现在副屏。
3. 若需要在 Panel 内“画中画”显示，而不是独立窗口，后续可加：
   - 用 `Browser.getWindowForTarget` 拿到 HWND 级别句柄（Windows 下需额外原生调用），
   - 或改为 `--headless=new` + 持续截图流（`browser_screenshot` 已具备逐帧能力）。
   当前版本不包含这两种嵌入方式，避免引入未验证的原生依赖。

## 已验证

本机（Windows，单屏 1280×800）可见模式实测：

```
INFO  {"left":10,"top":10,"width":1296,"height":888}
MOVED {"left":80,"top":80,"width":1100,"height":720}
INFO2 {"left":80,"top":80,"width":1100,"height":720}
```

副屏坐标移动逻辑与单屏一致，仅依赖显示器坐标；双屏环境未在本机验证。
