@echo off
setlocal
set "ROOT=%~dp0"
cd /d "%ROOT%"

REM --- Portable Python resolution -----------------------------------------
REM Order: bundled .venv interpreter -> python on PATH -> 'py -3' launcher.
REM No build-machine absolute path is ever hardcoded here.
set "PY="
if exist "%ROOT%.venv\Scripts\python.exe" (
  set "PY=%ROOT%.venv\Scripts\python.exe"
) else (
  where python >nul 2>nul
  if not errorlevel 1 (
    set "PY=python"
  ) else (
    for /f "delims=" %%i in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do set "PY=%%i"
  )
)
if not defined PY (
  echo [ERROR] Python not found. Run install.cmd first ^(needs official Python 3.12/3.13^).
  exit /b 1
)
if not exist "%ROOT%.venv\Scripts\python.exe" (
  echo [ERROR] .venv is missing. Run install.cmd first to build an independent environment.
  exit /b 1
)
REM --- End portable Python resolution -------------------------------------

if not exist "%ROOT%personal\cli.py" (
  echo [ERROR] personal\cli.py not found. The release tree looks incomplete; re-extract the zip.
  exit /b 2
)

echo ==================================================
echo  AgentHub V1.4.2 Personal - starting
echo ==================================================
if not exist "%ROOT%config.json" (
  echo [WARN] config.json not found yet.
  echo        Run wizard.cmd once ^(default: client local, mode offline^).
)
echo [INFO] install root: %ROOT%
echo [INFO] local-only panel, no model calls, no credentials required.

REM Idempotent first-run bootstrap: writable dirs + two synthetic sample projects.
"%PY%" -B -X utf8 "%ROOT%scripts\first_run_bootstrap.py" --root "%ROOT:~0,-1%"

if not defined AGENTHUB_PANEL_PORT set "AGENTHUB_PANEL_PORT=8765"
echo Launching AgentHub personal panel ^(127.0.0.1:%AGENTHUB_PANEL_PORT% only^) ...
"%PY%" -B -X utf8 "%ROOT%scripts\panel_ctl.py" start
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  echo [HINT] Panel did not start. Fix it with one of these:
  echo   - port busy:   set AGENTHUB_PANEL_PORT=8781 ^& start.cmd
  echo   - read log:    type "%ROOT%scripts\state\panel.log"
  echo   - diagnose:    doctor.cmd
  exit /b %RC%
)
echo.
echo [OK] Panel: http://127.0.0.1:%AGENTHUB_PANEL_PORT%
echo [NEXT] Local demo: run_demo.cmd    ^| Stop: stop.cmd    ^| Self-check: doctor.cmd
exit /b 0
