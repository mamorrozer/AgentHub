@echo off
setlocal
set "ROOT=%~dp0"
cd /d "%ROOT%"
set "PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [ERROR] .venv is missing. Run install.cmd first.
  exit /b 1
)
echo Controller MCP stdio ping ^(no model calls, no account needed^) ...
"%PY%" -B -X utf8 "%ROOT%scripts\mcp_ping_controller.py" --root "%ROOT:~0,-1%" --json "%ROOT%scripts\state\mcp_ping.json"
exit /b %ERRORLEVEL%
