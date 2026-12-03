@echo off
setlocal
cd /d "%~dp0"
rem v0.4.0: same program root and external data root as start.cmd
if not defined AGENTHUB_DATA_DIR call "%~dp0scripts\data_root_env.cmd"
if not defined AGENTHUB_DATA_DIR (
  echo [REFUSED] AGENTHUB_DATA_DIR is not configured. Run wizard.cmd --data-root ^<absolute path^>.
  exit /b 5
)
set "AGENTHUB_APP_ROOT=%~dp0"
set "PYTHONPATH=%~dp0;%~dp0src"
set "AH_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%AH_PY%" (
  echo [agenthub-admin] .venv is missing. Run install.cmd first.
  exit /b 2
)
"%AH_PY%" -X utf8 -B "%~dp0scripts\agenthub_admin.py" %*
exit /b %ERRORLEVEL%
