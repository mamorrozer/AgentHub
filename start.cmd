@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
set "ROOT=%~dp0"
cd /d "%ROOT%"
set "MODE=start"
set "PORT="
set "OPEN=1"

:parse
if "%~1"=="" goto dispatch
if /i "%~1"=="--help" goto usage
if /i "%~1"=="-h" goto usage
if /i "%~1"=="/?" goto usage
if /i "%~1"=="--version" (
  set "MODE=version"
  shift
  goto parse
)
if /i "%~1"=="--status" (
  set "MODE=status"
  shift
  goto parse
)
if /i "%~1"=="--check" (
  set "MODE=check"
  shift
  goto parse
)
if /i "%~1"=="--diagnose" (
  set "MODE=diagnose"
  shift
  goto parse
)
if /i "%~1"=="--no-browser" (
  set "OPEN=0"
  shift
  goto parse
)
if /i "%~1"=="--port" (
  if "%~2"=="" goto missing_port
  set "PORT=%~2"
  shift
  shift
  goto parse
)
echo [ERROR] E_UNKNOWN_ARG  unknown argument: %~1
echo         Run: start.cmd --help
exit /b 2

:missing_port
echo [ERROR] E_ARGUMENT_VALUE_MISSING  --port requires a console port.
echo [FIX ] Run start.cmd --help for examples.
exit /b 2

:usage
echo AgentHub start.cmd  (v0.4.2 AF04)
echo.
echo   start.cmd                    Start the local console, then print the status card.
echo   start.cmd --port 8781        Start on this port for this run.
echo   start.cmd --status           Show version / build / data root / running instance.
echo   start.cmd --version          Print version and build id only.
echo   start.cmd --check            Read-only preflight: interpreter, data root, port owner.
echo   start.cmd --diagnose         Print a redacted, copyable diagnostic bundle.
echo   start.cmd --no-browser       Start without opening a browser window.
echo   start.cmd --help             This text; it never starts or stops anything.
echo.
echo Exit codes: 0 ok / 1 no venv / 2 bad arg / 3 info unavailable / 5 port conflict
echo             6 already running (treated as success) / 7 stale listener
exit /b 0

:dispatch
set "INFO_PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%INFO_PY%" set "INFO_PY=python"
if /i "%MODE%"=="version" goto do_version
if /i "%MODE%"=="status" goto do_status
if /i "%MODE%"=="check" goto do_check
if /i "%MODE%"=="diagnose" goto do_diagnose

rem ---- real start -------------------------------------------------------
if not exist "%ROOT%.venv\Scripts\python.exe" (
  echo [ERROR] E_VENV_MISSING  .venv is missing. Run install.cmd first ^(official Python 3.12^).
  exit /b 1
)
if not exist "%ROOT%src\personal\cli.py" (
  echo [ERROR] E_CORE_MISSING  Core files are missing. Re-extract the release zip.
  exit /b 2
)
if not exist "%ROOT%src\app\server\l05_server.py" (
  echo [ERROR] E_CONSOLE_MISSING  L05 console files are missing. Re-extract the release zip.
  exit /b 2
)
if not defined AGENTHUB_DATA_DIR call "%~dp0scripts\data_root_env.cmd"
if not defined AGENTHUB_DATA_DIR (
  echo [STOP] E_DATA_ROOT_UNSET  No data root is declared.
  echo [FIX ] wizard.cmd --data-root ^<absolute path outside the program folder^>
  exit /b 5
)
if defined PORT set "AGENTHUB_PANEL_PORT=%PORT%"
set "PYTHONPATH=%ROOT%;%ROOT%src"

set "GATE_PORT_FILE=%TEMP%\af04_gate_port_%RANDOM%%RANDOM%.txt"
"%INFO_PY%" -B -X utf8 -m agenthub_onboarding --root "%ROOT:~0,-1%" port --action start-gate --emit "%GATE_PORT_FILE%"
set "GATE_RC=!ERRORLEVEL!"
if "!GATE_RC!"=="6" (
  if exist "%GATE_PORT_FILE%" del "%GATE_PORT_FILE%" >nul 2>nul
  echo [OK] Already running; nothing was started.
  exit /b 0
)
if not "!GATE_RC!"=="0" (
  if exist "%GATE_PORT_FILE%" del "%GATE_PORT_FILE%" >nul 2>nul
  echo [STOP] Port gate refused to start [rc=!GATE_RC!].
  echo [FIX ] Read the lines above, or run: start.cmd --diagnose
  exit /b !GATE_RC!
)
set "EFFECTIVE_PORT="
if exist "%GATE_PORT_FILE%" for /f "usebackq delims=" %%p in ("%GATE_PORT_FILE%") do set "EFFECTIVE_PORT=%%p"
if exist "%GATE_PORT_FILE%" del "%GATE_PORT_FILE%" >nul 2>nul
if not defined EFFECTIVE_PORT set "EFFECTIVE_PORT=8765"

set "AGENTHUB_N02_CONFIG=%AGENTHUB_DATA_DIR%\config\n02.json"
set "AGENTHUB_ENGINEERING_ROOT=%AGENTHUB_DATA_DIR%\engineering"
set "L05_DATA_DIR=%AGENTHUB_DATA_DIR%"
if not defined AGENTHUB_RUNTIME_SELECTOR set "AGENTHUB_RUNTIME_SELECTOR=%AGENTHUB_DATA_DIR%\runtime"

echo ==================================================
for /f "delims=" %%v in ('call "%ROOT%scripts\ah_version.cmd"') do set "AH_VERSION=%%v"
if not defined AH_VERSION set "AH_VERSION=unknown"
echo  AgentHub %AH_VERSION%  -  local console
echo ==================================================
echo [1/3] bootstrap data root (no network, no model call)
"%ROOT%.venv\Scripts\python.exe" -B -X utf8 "%ROOT%scripts\v040_bootstrap.py" --data-root "%AGENTHUB_DATA_DIR%"
if errorlevel 1 (
  echo [ERROR] E_BOOTSTRAP  v0.4.0 bootstrap failed. Run doctor.cmd --explain
  exit /b 3
)

echo [2/3] start console on port %EFFECTIVE_PORT%
set "OPENARG="
if "%OPEN%"=="0" set "OPENARG=--no-open"
"%ROOT%.venv\Scripts\python.exe" -B -X utf8 "%ROOT%scripts\l05_ctl.py" --port %EFFECTIVE_PORT% start %OPENARG%
if errorlevel 1 (
  echo.
  echo [ERROR] Console did not start. Common causes and fixes:
  echo   port %EFFECTIVE_PORT% taken by another app   ^-^> start.cmd --port 8781
  echo   stale listener from this root               ^-^> stop.cmd, then start.cmd
  echo   missing dependency                          ^-^> install.cmd --resume
  echo   log: %AGENTHUB_DATA_DIR%\l05_ctl\l05.log
  echo [HINT ] start.cmd --diagnose copies a redacted bundle.
  exit /b 4
)

if errorlevel 1 exit /b 1
echo [3/3] status
"%ROOT%.venv\Scripts\python.exe" -B -X utf8 -m agenthub_onboarding --root "%ROOT:~0,-1%" status
echo.
if errorlevel 1 exit /b 1
echo [OK] console: http://127.0.0.1:%EFFECTIVE_PORT%
echo [NEXT] stop.cmd   /   doctor.cmd --explain   /   diagnose.cmd --copy
exit /b 0

:do_version
"%INFO_PY%" -B -X utf8 -m agenthub_onboarding --root "%ROOT:~0,-1%" version
exit /b %ERRORLEVEL%

:do_status
"%INFO_PY%" -B -X utf8 -m agenthub_onboarding --root "%ROOT:~0,-1%" status
exit /b %ERRORLEVEL%

:do_check
"%INFO_PY%" -B -X utf8 -m agenthub_onboarding --root "%ROOT:~0,-1%" preflight
exit /b %ERRORLEVEL%

:do_diagnose
"%INFO_PY%" -B -X utf8 -m agenthub_onboarding --root "%ROOT:~0,-1%" diagnose
exit /b %ERRORLEVEL%
