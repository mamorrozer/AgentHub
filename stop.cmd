@echo off
setlocal
set "ROOT=%~dp0"
cd /d "%ROOT%"
if not defined AGENTHUB_DATA_DIR call "%~dp0scripts\data_root_env.cmd"
if not defined AGENTHUB_DATA_DIR (
  echo [REFUSED] AGENTHUB_DATA_DIR is not configured. Run wizard.cmd --data-root ^<absolute path^>.
  exit /b 5
)
if not exist "%ROOT%.venv\Scripts\python.exe" (
  echo [ERROR] .venv is missing. Run install.cmd first.
  exit /b 1
)
if not defined AGENTHUB_PANEL_PORT set "AGENTHUB_PANEL_PORT=8765"
echo Stopping AgentHub v0.4.0-preview console ...
"%ROOT%.venv\Scripts\python.exe" -B -X utf8 "%ROOT%scripts\l05_ctl.py" --port %AGENTHUB_PANEL_PORT% stop
exit /b %ERRORLEVEL%
