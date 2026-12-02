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
  echo [ERROR] Python not found. Run install.cmd first ^(official Python 3.12/3.13^).
  exit /b 1
)
REM --- End portable Python resolution -------------------------------------

echo Stopping AgentHub personal panel ...
"%PY%" -B -X utf8 "%ROOT%scripts\panel_ctl.py" stop
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo [HINT] No verified panel was stopped. Check the pid/log in %ROOT%scripts\state
  echo        and do not kill a process that does not belong to this install.
)
exit /b %RC%
