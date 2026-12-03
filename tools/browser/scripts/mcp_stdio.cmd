@echo off
rem MCP stdio server. stdout is protocol-only; run from an MCP client, not a shell.
setlocal
cd /d "%~dp0.."
node mcp\server.mjs
endlocal
