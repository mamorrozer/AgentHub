# 能力等级说明

- `native`：本机可执行、有测试证据
- `adapter`：通过协议调用已存在服务，本机配置后可用
- `declared`：契约存在，但当前无实现/无连接/未核实 -> 路由拒绝
- `unsupported`：明确不支持

`Backend.require(tool)` 对 `declared` 与 `unsupported` 都抛
`BACKEND_CAPABILITY_MISSING`，避免"先试一下"的不确定性。
