@echo off
setlocal
cd /d "%~dp0"
set "AH_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%AH_PY%" (
  echo [agenthub-admin] .venv is missing. Run install.cmd first.
  exit /b 2
)
"%AH_PY%" -X utf8 -B "%~dp0scripts\agenthub_admin.py" %*
exit /b %ERRORLEVEL%
