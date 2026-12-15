@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI\"
cd /d "%ROOT%"
set "MODE=stop"

:parse
if "%~1"=="" goto dispatch
if /i "%~1"=="--help" goto usage
if /i "%~1"=="-h" goto usage
if /i "%~1"=="/?" goto usage
if /i "%~1"=="--status" (
  set "MODE=status"
  shift
  goto parse
)
if /i "%~1"=="--diagnose" (
  set "MODE=diagnose"
  shift
  goto parse
)
echo [ERROR] E_UNKNOWN_ARG  unknown argument: %~1
echo         Run: stop.cmd --help
exit /b 2

:usage
echo AgentHub stop.cmd  (v0.4.2 AF04)
echo.
echo   stop.cmd             Stop only the console instance recorded for this program root.
echo   stop.cmd --status    Show whether this root has a live console (no kill).
echo   stop.cmd --help      This text; it never stops anything.
echo.
echo Safety: a listener is stopped only when its command line names this root's
echo app/server/l05_server.py on this port, and the pid record matches. A foreign
echo app, an adjacent installation or a reused pid is reported and left running.
echo Exit codes: 0 stopped or nothing to stop / 6 foreign listener / 7 stop timeout
exit /b 0

:dispatch
set "INFO_PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%INFO_PY%" (
  echo [ERROR] E_VENV_MISSING  .venv is missing. Run install.cmd first.
  exit /b 1
)
set "PYTHONPATH=%ROOT%;%ROOT%src"
if /i "%MODE%"=="status" goto do_status
if /i "%MODE%"=="diagnose" goto do_diagnose

if not defined AGENTHUB_DATA_DIR call "%ROOT%scripts\data_root_env.cmd"
if not defined AGENTHUB_DATA_DIR (
  echo [STOP] E_DATA_ROOT_UNSET  No data root is declared; nothing to address.
  echo [FIX ] wizard.cmd --data-root ^<absolute path^>
  exit /b 5
)
for /f "delims=" %%v in ('call "%ROOT%scripts\ah_version.cmd"') do set "AH_VERSION=%%v"
if not defined AH_VERSION set "AH_VERSION=unknown"
echo Stopping AgentHub %AH_VERSION% console (this root only) ...
set "PORTARG="
if defined AGENTHUB_PANEL_PORT set "PORTARG=--port !AGENTHUB_PANEL_PORT!"
"%INFO_PY%" -B -X utf8 "%ROOT%scripts\l05_ctl.py" !PORTARG! stop
set "RC=!ERRORLEVEL!"
echo.
if "!RC!"=="0" (
  echo [OK] Console stopped; no other process was touched.
) else if "!RC!"=="6" (
  echo [INFO] E_FOREIGN_LISTENER  The port is held by a process that is not this root's console.
  echo [FIX ] Nothing was killed. Review: start.cmd --check
) else if "!RC!"=="7" (
  echo [ERROR] E_STOP_TIMEOUT  Stop was sent but the port did not free in time.
  echo [FIX ] start.cmd --diagnose ^(log path is in the status card^)
) else (
  echo [ERROR] Stop returned !RC!. Run doctor.cmd --explain
)
exit /b !RC!

:do_status
"%INFO_PY%" -B -X utf8 -m agenthub_onboarding --root "%ROOT:~0,-1%" status
exit /b %ERRORLEVEL%

:do_diagnose
"%INFO_PY%" -B -X utf8 -m agenthub_onboarding --root "%ROOT:~0,-1%" diagnose
exit /b %ERRORLEVEL%
