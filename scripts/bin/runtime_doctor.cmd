@echo off
setlocal
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI\"
set "PYTHON=%ROOT%.venv\Scripts\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"
set "PYTHONPATH=%ROOT%;%ROOT%src"
set "AGENTHUB_APP_ROOT=%ROOT%"
if not defined AGENTHUB_DATA_DIR call "%ROOT%scripts\data_root_env.cmd"
if not defined AGENTHUB_DATA_DIR (
  echo [REFUSED] AGENTHUB_DATA_DIR is not configured. Run wizard.cmd --data-root ^<absolute path^>.
  exit /b 9
)
if not defined AGENTHUB_N02_CONFIG set "AGENTHUB_N02_CONFIG=%AGENTHUB_DATA_DIR%\config\n02.json"
if not defined AGENTHUB_ENGINEERING_ROOT set "AGENTHUB_ENGINEERING_ROOT=%AGENTHUB_DATA_DIR%\engineering"
if not defined L05_DATA_DIR set "L05_DATA_DIR=%AGENTHUB_DATA_DIR%"
rem B5 (AD01): selector env is a directory; switch.py appends ACTIVE_BASELINE.json.
if not defined AGENTHUB_RUNTIME_SELECTOR set "AGENTHUB_RUNTIME_SELECTOR=%AGENTHUB_DATA_DIR%\runtime"
"%PYTHON%" -B -X utf8 "%ROOT%scripts\runtime_doctor.py" %*
exit /b %ERRORLEVEL%
