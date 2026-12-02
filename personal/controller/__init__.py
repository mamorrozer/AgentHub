"""AgentHub Leader Controller (TASK45): thin control layer over personal.core / v14.

No second scheduler for execution: dispatch still goes through personal.core.dispatch
in a background `personal/cli.py execute` process. This package adds assignment
scoring, compact handoff, session index, and a CLI/MCP front-end.
"""
VERSION = "1.4.2"  # MCP client compatibility version for AgentHub v0.1.0-preview distribution
