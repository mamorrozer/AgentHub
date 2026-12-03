@echo off
setlocal
set "ROOT=%~dp0"
set "PYTHON=%ROOT%.venv\Scripts\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"
set "PYTHONPATH=%ROOT%;%ROOT%src"
set "AGENTHUB_APP_ROOT=%ROOT%"
if not defined AGENTHUB_DATA_DIR call "%~dp0scripts\data_root_env.cmd"
if not defined AGENTHUB_DATA_DIR (
  echo [REFUSED] AGENTHUB_DATA_DIR is not configured. Run wizard.cmd --data-root ^<absolute path^>.
  exit /b 9
)
"%PYTHON%" -B -X utf8 -m agenthub_runtime switch %*
exit /b %ERRORLEVEL%
