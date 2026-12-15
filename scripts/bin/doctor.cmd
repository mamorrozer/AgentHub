@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI\"
cd /d "%ROOT%"

if /i "%~1"=="--help" goto usage
if /i "%~1"=="-h" goto usage
if /i "%~1"=="/?" goto usage

set "INFO_PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%INFO_PY%" set "INFO_PY=python"
if not exist "%ROOT%.venv\Scripts\python.exe" (
  where python >nul 2>nul
  if errorlevel 1 (
    echo [ERROR] E_NO_PYTHON  .venv is missing and no python is on PATH.
    echo [FIX  ] install.cmd --check names the interpreter requirement.
    exit /b 3
  )
)
set "PYTHONPATH=%ROOT%;%ROOT%src"
"%INFO_PY%" -B -X utf8 -m agenthub_onboarding --root "%ROOT:~0,-1%" doctor %*
exit /b %ERRORLEVEL%

:usage
echo AgentHub doctor.cmd  (v0.4.2 AF04)
echo.
echo   doctor.cmd              Environment checks; each failure names its reason.
echo   doctor.cmd --explain    Also print code, owner and the exact fix per failure.
echo   doctor.cmd --copy       Build and copy a redacted diagnostic bundle.
echo   doctor.cmd --json       Machine-readable output (checks + explained + clients).
echo   doctor.cmd --help       This text; it never reads credentials or starts a service.
echo.
echo Client lines always show the actual reason per client - not an error count.
exit /b 0
