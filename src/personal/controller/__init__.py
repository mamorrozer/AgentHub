"""AgentHub Leader Controller (TASK45): thin control layer over personal.core / v14.

No second scheduler for execution: dispatch still goes through personal.core.dispatch
in a background `personal/cli.py execute` process. This package adds assignment
scoring, compact handoff, session index, and a CLI/MCP front-end.
"""
# MCP 协议兼容标签（不是产品版本）。产品版本唯一事实源是程序根的 VERSION.json：
# ``tools/leader_connect/contracts/compatibility.json`` 要求 serverInfo.version
# 落在 [1.4.2, 2.0.0)，因此这里保持 1.4.2；产品版本通过 initialize 的
# ``productVersion`` 字段（读 VERSION.json）同时暴露给客户端。
VERSION = "1.4.2"
VERSION_ROLE = "mcp_compat_tag"
