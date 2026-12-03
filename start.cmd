@echo off
setlocal
set "ROOT=%~dp0"
cd /d "%ROOT%"

set "PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [ERROR] .venv is missing. Run install.cmd first ^(official Python 3.12^).
  exit /b 1
)

if not exist "%ROOT%personal\cli.py" (
  echo [ERROR] Core is missing. Re-extract the release zip.
  exit /b 2
)
if not exist "%ROOT%app\server\l05_server.py" (
  echo [ERROR] L05 console is missing. Re-extract the release zip.
  exit /b 2
)

if not defined AGENTHUB_PANEL_PORT set "AGENTHUB_PANEL_PORT=8765"
set "AGENTHUB_DATA_DIR=%ROOT%data"

echo ==================================================
echo  AgentHub v0.2.0-preview - unified console
echo ==================================================
echo [INFO] root: %ROOT%
echo [INFO] local only: 127.0.0.1:%AGENTHUB_PANEL_PORT%, no model call by default

"%PY%" -B -X utf8 "%ROOT%scripts\first_run_bootstrap.py" --root "%ROOT:~0,-1%"
if errorlevel 1 (
  echo [ERROR] first-run bootstrap failed.
  exit /b 3
)

"%PY%" -B -X utf8 "%ROOT%scripts\l05_ctl.py" --port %AGENTHUB_PANEL_PORT% start
if errorlevel 1 (
  echo.
  echo [HINT] port busy: set AGENTHUB_PANEL_PORT=8781 ^& start.cmd
  echo [HINT] log: type "%ROOT%scripts\state\l05.log"
  exit /b 4
)
echo.
echo [OK] Eight-page console: http://127.0.0.1:%AGENTHUB_PANEL_PORT%
echo [NEXT] Manual budget approval: agenthub-admin.cmd budget-list
echo [STOP] stop.cmd
exit /b 0
