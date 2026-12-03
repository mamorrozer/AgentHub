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

set "PYTHONPATH=%ROOT%;%ROOT%src"

if not defined AGENTHUB_PANEL_PORT set "AGENTHUB_PANEL_PORT=8765"

rem v0.4.0: one program root, one *external* user data root.
if not defined AGENTHUB_DATA_DIR call "%~dp0scripts\data_root_env.cmd"
if not defined AGENTHUB_DATA_DIR (
  echo [REFUSED] AGENTHUB_DATA_DIR is not configured. Run wizard.cmd --data-root ^<absolute path^>.
  exit /b 5
)
set "AGENTHUB_N02_CONFIG=%AGENTHUB_DATA_DIR%\config\n02.json"
set "AGENTHUB_ENGINEERING_ROOT=%AGENTHUB_DATA_DIR%\engineering"
set "L05_DATA_DIR=%AGENTHUB_DATA_DIR%"
set "AGENTHUB_RUNTIME_SELECTOR=%AGENTHUB_DATA_DIR%\runtime\ACTIVE_BASELINE.json"

echo ==================================================
echo  AgentHub v0.4.0-preview - unified console
echo ==================================================
echo [INFO] root: %ROOT%
echo [INFO] data: %AGENTHUB_DATA_DIR%
echo [INFO] local only: 127.0.0.1:%AGENTHUB_PANEL_PORT%, no model call by default

"%PY%" -B -X utf8 "%ROOT%scripts\v030_bootstrap.py" --root "%ROOT:~0,-1%" --data-root "%AGENTHUB_DATA_DIR%" --port %AGENTHUB_PANEL_PORT%
if errorlevel 1 (
  echo [ERROR] v0.4.0 bootstrap failed.
  exit /b 3
)

rem v0.4.0: all mutable state lives in AGENTHUB_DATA_DIR; the program root
rem is never seeded with runtime data.

"%PY%" -B -X utf8 "%ROOT%scripts\l05_ctl.py" --port %AGENTHUB_PANEL_PORT% start
if errorlevel 1 (
  echo.
  echo [HINT] port busy: set AGENTHUB_PANEL_PORT=8781 ^& start.cmd
  echo [HINT] log: type "%AGENTHUB_DATA_DIR%\l05_ctl\l05.log"
  exit /b 4
)
echo.
echo [OK] Eight-page console: http://127.0.0.1:%AGENTHUB_PANEL_PORT%
echo [NEXT] Unified admin: agenthub-admin.cmd status
echo [NEXT] Runtime doctor: agenthub-admin.cmd runtime-doctor
echo [STOP] stop.cmd
exit /b 0
