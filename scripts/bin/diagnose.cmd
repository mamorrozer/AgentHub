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
set "PYTHONPATH=%ROOT%;%ROOT%src"
"%INFO_PY%" -B -X utf8 -m agenthub_onboarding --root "%ROOT:~0,-1%" diagnose --copy %*
exit /b %ERRORLEVEL%

:usage
echo AgentHub diagnose.cmd  (v0.4.2 AF04)
echo.
echo   diagnose.cmd           Print and copy a redacted diagnostic bundle.
echo   diagnose.cmd --json    Print only the bundle path and copy result.
echo   diagnose.cmd --help    This text; it reads no credential file.
exit /b 0
