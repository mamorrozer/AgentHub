# ChatGPT 官方连接方式调查（2026-12-02）

本文件只记录**官方文档当前写明的内容**与本桥的适配结论。没有创建隧道、没有修改账号、没有把本机服务暴露到公网。

## 1. 官方入口与传输

截至 2026-12-02，OpenAI 帮助中心《Connecting custom MCP servers in ChatGPT》写明：

- 在 ChatGPT 网页版 **Plugins** 页面点加号，选择 **Add custom MCP server**；当前流程不需要先开 Developer Mode，但需要逐服务器确认风险提示。
- **Connection** 有两种：
  1. 公开的 **HTTPS MCP endpoint**；
  2. **Secure MCP Tunnel**：选择一个可用隧道或填写 `tunnel_id`。
- 自定义 MCP 服务器与完整 MCP 支持面向 **ChatGPT Business、Enterprise/Edu**（网页版）；Business 只有管理员/所有者可创建和发布；Enterprise/Edu 可用 RBAC 授权创建、控制访问。
- **Pro** 用户可以连接带 **read/fetch** 权限的自定义 MCP 服务器；完整 MCP 目前只给 Business/Enterprise/Edu。
- **Plus 没有出现在该帮助页的可用计划列表中**。页面也没有说 Plus 可以通过某个设置开启自定义 MCP。
- 官方 FAQ 明确：**不能直接连接本地 MCP 服务器**。本地、私有网络或开发机上的服务要用 **Secure MCP Tunnel** 接入，而不是把端口暴露到公网。
- 移动端不支持，仅 Web。
- 已发布的连接使用“冻结”的工具快照；服务器后续改工具定义，需要管理员刷新/重新发布。

来源：

- https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt

## 2. Secure MCP Tunnel 的官方要求

OpenAI 开发者文档《Secure MCP Tunnel》写明：

1. 在 Platform 的 tunnel 设置中创建/管理 OpenAI 托管的隧道端点；
2. 在能访问私有 MCP 服务器的网络内运行 `tunnel-client`；
3. 用隧道身份和私有 MCP 地址配置 `tunnel-client`；
4. OpenAI 产品把 MCP 请求发到托管的隧道端点；
5. `tunnel-client` 长轮询、转发 JSON-RPC、回传响应。

权限是分开的：

- 创建/编辑隧道：Platform 组织的 Tunnels **Read + Manage**；
- 运行 `tunnel-client` 或在创建 app 时选择隧道：Tunnels **Read + Use**；
- 隧道权限是 **Platform 组织级**，不是项目级；
- ChatGPT 侧仍需 workspace 管理员允许添加和使用自定义 MCP；
- 隧道必须关联目标 ChatGPT workspace，否则 ChatGPT 看不到。

来源：

- https://developers.openai.com/api/docs/guides/secure-mcp-tunnels
- https://github.com/openai/tunnel-client

## 3. 对本桥的结论

| 项目 | 结论 |
|---|---|
| 本桥当前传输 | STDIO + `127.0.0.1` HTTP，Bearer，非 OAuth |
| ChatGPT 能否直接连 `127.0.0.1` | **不能**；官方明确本地服务不能直接连 |
| 是否创建了隧道 | **没有** |
| 是否暴露公网 | **没有**；无端口映射、无反向代理、无防火墙改动 |
| 是否修改 ChatGPT 账号/工作区 | **没有** |
| Plus 网页接入 | **未验证**；当前官方自定义 MCP 帮助页未列 Plus，不能宣称可用 |
| Pro | 官方称可连接 read/fetch；本桥未做账号实测 |
| Business/Enterprise/Edu | 官方称支持完整 MCP；本桥未做账号实测 |
| 未来可行路径 | 用户/组织授权后，用 Secure MCP Tunnel + tunnel-client；仍需 workspace 管理员批准；本轮不做 |

### 明确不宣称

- 不宣称“ChatGPT Plus 已可直接接入本桥”。
- 不宣称“本桥已通过 ChatGPT 网页验证”。
- 不宣称“只要开隧道就能用”；还受 workspace、计划、RBAC、账号能力限制。
- 不宣称本桥 HTTP 是 OAuth 或可被远程 ChatGPT 直接消费。

### 如果未来要接

前置条件（全部满足才启动，且需用户单独批准）：

1. 目标 ChatGPT 工作区明确支持自定义 MCP（Business/Enterprise/Edu 或 Pro 的 read/fetch 范围）；
2. 有权限的 Platform 组织创建隧道，并关联目标 workspace；
3. 在能访问本机的网络内运行 `tunnel-client`，不把 `127.0.0.1:8767` 直接暴露；
4. 评估 Bearer token、OAuth、mTLS、出站代理、审计与数据边界；
5. 只读工具先行；写工具按 `docs/WRITE_DESIGN.md` 的独立审批设计，默认关闭。

本轮到此为止，不执行上述任何一步。

## 4. 信息时效与冲突

- 以上以 2026-12-02 抓取到的官方帮助页和开发者文档为准。
- 旧文章可能出现“Plus/Pro 开 Developer Mode 即可连接”的说法；当前自定义 MCP 帮助页没有把 Plus 列入可用计划，因此**旧说法不能作为 Plus 可用证据**。
- 计划、入口名称、权限模型可能随 OpenAI 更新；接入前必须重新核对官方页面和账号实际 UI。
