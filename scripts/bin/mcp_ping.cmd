@echo off
setlocal
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI\"
cd /d "%ROOT%"
set "PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [ERROR] .venv is missing. Run install.cmd first.
  exit /b 1
)

rem v0.3.0: evidence goes to the external data root, never into the program root.
if not defined AGENTHUB_DATA_DIR call "%ROOT%scripts\data_root_env.cmd"
if not defined AGENTHUB_DATA_DIR (
  echo [REFUSED] AGENTHUB_DATA_DIR is not configured. Run wizard.cmd --data-root ^<absolute path^>.
  exit /b 9
)
if not exist "%AGENTHUB_DATA_DIR%\" (
  echo [REFUSED] data root does not exist: %AGENTHUB_DATA_DIR%
  exit /b 9
)
set "OUT=%AGENTHUB_DATA_DIR%\mcp_ping.json"

echo Controller MCP stdio ping ^(no model calls, no account needed^) ...
"%PY%" -B -X utf8 "%ROOT%scripts\mcp_ping_controller.py" --root "%ROOT:~0,-1%" --json "%OUT%"
exit /b %ERRORLEVEL%
