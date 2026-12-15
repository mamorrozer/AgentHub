# guest 后端实现备注

- 只做客户端：`POST /v1/tool/{name}`，body JSON。
- 签名严格按 K04 `protocol._mac`：
  `HMAC-SHA256(secret, f"{METHOD}\n{PATH}\n{TS}\n{NONCE}\n{sha256(body)}")`。
- capability 从 K04 的 `k04.capabilities/1` 文件读取；取第一个未过期项。
- scope 不匹配在本地就拒绝（`GUEST_SCOPE_DENIED`），不发无权限请求。
- 连续 3 次连接失败 -> `GUEST_LINK_LOST`，交给会话层置 stop。
- 未配置端点 -> `available()=False`，能力声明为 `declared`，路由直接拒绝。
- 不调用 `vmrun`，不写 `.vmx`，不做快照。
