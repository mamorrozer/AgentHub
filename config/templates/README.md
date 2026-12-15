# Project-scoped Controller MCP templates

These templates write no global client settings. Replace `<PYTHON_EXE>`, `<AGENTHUB_ROOT>`, and `<PROJECTS_DIRECTORY>` with absolute local paths. Use the Python executable installed by `install.cmd` (`.venv\Scripts\python.exe`) after installation.

For generated and validated configs, run `python tools/leader_connect/generate_project_config.py --project <PROJECT_DIRECTORY> --root <AGENTHUB_ROOT> --python <PYTHON_EXE>`. Review the generated `.mcp.json`, `.agents/mcp_config.json`, and `.codex/config.toml` before loading them. This only configures MCP access; it does not grant online Worker permission.
