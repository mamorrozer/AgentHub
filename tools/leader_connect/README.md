# Leader MCP integration tools

Offline utilities for a real project-scoped MCP client:

- `generate_project_config.py`: writes only under the specified project and refuses legacy Gateway replacement unless explicitly requested.
- `agenthub_leader_launcher.py`: prints a project command, checks the package root, or performs a real stdio MCP self-test.
- `detect_mcp_binding.py`: read-only scan of project and explicitly selected client configuration files.
- `verify_controller_mcp.py`: offline MCP business-flow verification using Local steps and synthetic files; no model Worker is started.

The `contracts/` directory carries the J01 18-tool contract snapshot. The runtime version is checked against the installed package. See `docs/LEADER_CONNECT.md` and `config_templates/`.
