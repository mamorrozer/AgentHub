@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI\"
cd /d "%ROOT%"

if /i "%~1"=="--help" goto usage
if /i "%~1"=="-h" goto usage
if /i "%~1"=="/?" goto usage

if not exist "%ROOT%.venv\Scripts\python.exe" (
  echo [ERROR] E_VENV_MISSING  .venv is missing.
  echo [FIX  ] Run install.cmd first; it will explain the interpreter requirement.
  exit /b 1
)
set "PYTHONPATH=%ROOT%;%ROOT%src"
"%ROOT%.venv\Scripts\python.exe" -B -X utf8 -m agenthub_onboarding --root "%ROOT:~0,-1%" wizard %*
set "RC=!ERRORLEVEL!"
if "!RC!"=="0" (
  echo.
  echo [NEXT] start.cmd  ^(prints version, data root, instance and diagnostics entry^)
) else (
  echo.
  echo [HINT] wizard exited !RC!. For a read-only view: wizard.cmd --dry-run
  echo [HINT] Reasons and fixes: doctor.cmd --explain
)
exit /b !RC!

:usage
echo AgentHub wizard.cmd  (v0.4.2 AF04 first-run wizard)
echo.
echo   wizard.cmd                         Interactive: install path, Python, data root, port
echo                                      and client reasons are shown FIRST; config.json last.
echo   wizard.cmd --client local --mode offline --yes
echo                                      Non-interactive with the displayed defaults.
echo   wizard.cmd --data-root "%%LOCALAPPDATA%%\AgentHub\data\v0.4.2"
echo                                      Explicit data root (absolute, outside the program root).
echo   wizard.cmd --port 8781             Record the console port for start.cmd.
echo   wizard.cmd --dry-run               Show the card and the answers; write nothing.
echo   wizard.cmd --allow-data-root-change
echo                                      Allow a NEW empty data root; old data is never migrated.
echo   wizard.cmd --help                  This text; it never writes config.json.
echo.
echo Python support: 3.12 VERIFIED only; 3.13 is UNVERIFIED and refused by install/wizard.
exit /b 0
