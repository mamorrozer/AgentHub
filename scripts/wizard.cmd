@echo off
setlocal EnableDelayedExpansion
set "ROOT=%~dp0"
if not exist "%ROOT%src\agenthub_install\__init__.py" if exist "%ROOT%..\src\agenthub_install\__init__.py" set "ROOT=%ROOT%.."
cd /d "%ROOT%"
set "ROOT=%CD%\"

set "PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [ERROR] .venv is missing. Run install.cmd first.
  exit /b 1
)
set "PYTHONPATH=%ROOT%src"

REM Non-interactive: wizard.cmd --client codex --mode offline
if not "%~1"=="" (
  "%PY%" -B -X utf8 -m agenthub_install.cli wizard --root "%ROOT:~0,-1%" %*
  set "RC=!ERRORLEVEL!"
  if "!RC!"=="0" (
    echo [NEXT] start.cmd
  ) else (
    echo [HINT] wizard returned !RC!. Run doctor.cmd and read the JSON failure item.
  )
  exit /b !RC!
)

echo ===== AgentHub first-run wizard =====
echo   client : local / codex / antigravity / doubao / multi
echo            local = offline only, no account, no AI client needed
echo   mode   : offline (default) / online
echo.
set "CLIENT="
set /p CLIENT=Client [local]:
if not defined CLIENT set "CLIENT=local"
for /f "tokens=*" %%a in ("!CLIENT!") do set "CLIENT=%%a"
echo !CLIENT! | findstr /i /c:"local" /c:"codex" /c:"antigravity" /c:"doubao" /c:"multi" >nul
if errorlevel 1 (
  echo [ERROR] Unknown client: !CLIENT!
  echo         Allowed: local, codex, antigravity, doubao, multi
  exit /b 2
)

set "MODE="
set /p MODE=Mode [offline]:
if not defined MODE set "MODE=offline"
for /f "tokens=*" %%a in ("!MODE!") do set "MODE=%%a"
echo !MODE! | findstr /i /c:"offline" /c:"online" /c:"low_cost" /c:"efficiency" /c:"personal_local" >nul
if errorlevel 1 (
  echo [ERROR] Unknown mode: !MODE!
  echo         Allowed: offline, online ^(offline keeps agents=local only^)
  exit /b 2
)

set "WORKSPACE=demo/workspace"
set /p WORKSPACE=Workspace [demo/workspace]:
if not defined WORKSPACE set "WORKSPACE=demo/workspace"

echo.
echo   data root: absolute, outside the program folder; user data is never migrated.
set "SUGGEST=%LOCALAPPDATA%\AgentHub\data\v0.4.0-preview"
rem AD05: suggested folder name follows VERSION.json, not a stale literal.
for /f "delims=" %%v in ('call "%~dp0ah_version.cmd"') do set "AH_VERSION=%%v"
if defined AH_VERSION set "SUGGEST=%LOCALAPPDATA%\AgentHub\data\v%AH_VERSION%"
set "DATA_ROOT="
set /p DATA_ROOT=Data root [%SUGGEST%]:
if not defined DATA_ROOT set "DATA_ROOT=%SUGGEST%"
if not exist "!DATA_ROOT!\" mkdir "!DATA_ROOT!"

"%PY%" -B -X utf8 -m agenthub_install.cli wizard --root "%ROOT:~0,-1%" --client "!CLIENT!" --mode "!MODE!" --workspace "!WORKSPACE!" --data-root "!DATA_ROOT!"
set "RC=!ERRORLEVEL!"
echo.
if "!RC!"=="0" (
  echo [DONE] config.json written: %ROOT%config.json
  echo [NEXT] start.cmd  ^(opens http://127.0.0.1:8765^)
) else (
  echo [HINT] Wizard failed ^(rc=!RC!^). If config already exists, add --force to overwrite.
)
exit /b !RC!
